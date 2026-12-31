"""Generated-web-UI identity wiring (v0.7 lane 2).

Returns an HTML/CSS/JS fragment the generator can embed in a Whole
Web app: person sign-in-shaped UI, session state, capability-aware
operation visibility (operations disabled -- or hidden -- with a
human reason when the signed-in person lacks a live grant), sign-out,
and audit-identity display.

Honest label, in the UI itself: the sign-in flow is a **demo/test
authenticator, NOT production WebAuthn** (the runtime side is the
HMAC test authenticator in ``whole/identity.py``). The fragment says
so visibly; do not remove that notice until a real WebAuthn verifier
is wired behind the same challenge/session endpoints.

Contract with the runtime (existing endpoints, see runtime.py):
``POST {api_base}/challenge`` then ``POST {api_base}/session`` for
the passkey-shaped test flow, ``GET {api_base}/me`` for session
state, ``DELETE {api_base}/person-sessions`` for sign-out. The JS
calls these with ``fetch`` and updates the fragment in place; the
server-rendered HTML already carries the correct initial state, so
the fragment is honest with JS disabled too.

Capability visibility is a *display* decision only. Hiding or
disabling a button is never enforcement -- the runtime API re-checks
the person's grant on every operation call.

Skin awareness: CSS uses the generator's variables (``--bg``,
``--ink``, ``--accent``, ``--on-accent``) and the component skin
tokens (``--w-radius``, ``--w-border``) with fallbacks, so the
fragment follows whichever skin/product tokens surround it. Every
interpolated value is HTML-escaped; the JS config is JSON with
``<`` neutralised exactly like the generator's, and JS writes text
via ``textContent`` only (no ``innerHTML`` with interpolated data).
"""
import html
import json
import re
import time

__all__ = ["identity_fragment", "render_identity_fragment",
           "capability_matrix", "DEMO_NOTICE",
           "passphrase_fragment", "PASSPHRASE_WARNING"]

DEMO_NOTICE = ("Demo/test authenticator — NOT production WebAuthn. "
               "For local development only; do not use for real "
               "accounts.")

# Shown verbatim in the passphrase UX. Honest limits, not fine print:
# encryption at rest does not stop XSS while unlocked, and there is
# no recovery without the passphrase or an opted-in recovery key.
PASSPHRASE_WARNING = (
    "Records on this device are encrypted with your passphrase. "
    "If you forget it, the records cannot be recovered unless you "
    "saved a recovery key. Anyone who can run scripts in this app "
    "while it is unlocked can read the records, so lock it when you "
    "step away, especially on a shared device.")

# Skin names are owned by whole.components / checker W021; this
# fragment only requires a safe identifier so new skins keep working
# without touching this module.
_SKIN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _scope_matches(granted, requested):
    if granted is None or granted == "*":
        return True
    if requested is None:
        return True
    return granted == requested


def capability_matrix(person, operations, *, roles=(), grants=(),
                      product=None, now=None):
    """Per-operation visibility verdicts for one person.

    ``person`` is a person dict (or None when signed out),
    ``operations`` a list of names or dicts
    ``{name, label?, actor?, entity?}``, ``grants`` the person's
    grant dicts as exported by ``IdentityStore.grants_for``.
    Returns [{name, label, actor, entity, allowed, reason}] where
    reason is human-readable and safe to display. An operation is
    allowed only by a live grant covering it (identity mode is
    grant-based; holding the actor role alone is explained, not
    silently allowed).
    """
    now = time.time() if now is None else now
    matrix = []
    for op in operations or ():
        if isinstance(op, str):
            op = {"name": op}
        name = str(op.get("name", ""))
        entry = {"name": name, "label": str(op.get("label") or name),
                 "actor": op.get("actor"), "entity": op.get("entity"),
                 "allowed": False, "reason": ""}
        if not person:
            entry["reason"] = "Sign in to use this operation."
            matrix.append(entry)
            continue
        if person.get("status") not in (None, "active"):
            entry["reason"] = "This person account is disabled."
            matrix.append(entry)
            continue
        covering = [g for g in grants or ()
                    if _scope_matches(g.get("operation"), name)
                    and _scope_matches(g.get("entity"),
                                       op.get("entity"))
                    and _scope_matches(g.get("product"), product)]
        live = [g for g in covering if not g.get("revoked")
                and not (g.get("expires_at") is not None
                         and now >= g["expires_at"])]
        if live:
            entry["allowed"] = True
            entry["reason"] = "Covered by your capability grant."
            entry["grant_id"] = live[0].get("id")
        elif covering and all(g.get("revoked") for g in covering):
            entry["reason"] = ("Your grant for this operation was "
                               "revoked.")
        elif covering:
            entry["reason"] = ("Your grant for this operation has "
                               "expired.")
        elif op.get("actor") and op["actor"] in (roles or ()):
            entry["reason"] = (f"Your {op['actor']} role covers this "
                               "operation, but you hold no capability "
                               "grant for it yet.")
        elif op.get("actor"):
            entry["reason"] = (f"Requires the {op['actor']} role and "
                               "a capability grant you do not hold.")
        else:
            entry["reason"] = ("You hold no capability grant for this "
                               "operation.")
        matrix.append(entry)
    return matrix


_CSS = """
.whole-identity{background:color-mix(in srgb,var(--bg,#fff8ec) 55%,white);
color:var(--ink,#1a1d16);border:var(--w-border,2px) solid var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);padding:20px;display:grid;gap:16px}
.whole-identity h2{margin:0;font-size:22px}
.whole-identity .wi-demo{border:2px dashed var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);padding:12px;font-weight:700}
.whole-identity .wi-session{display:flex;flex-wrap:wrap;gap:12px;
align-items:center;justify-content:space-between}
.whole-identity .wi-person{font-weight:800}
.whole-identity .wi-meta{opacity:.78;font-size:14px}
.whole-identity label{display:block;font-weight:600;margin:8px 0 4px}
.whole-identity input{width:100%;box-sizing:border-box;padding:12px;
border:var(--w-border,2px) solid var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);font:inherit;
background:#fff;color:var(--ink,#1a1d16)}
.whole-identity button{padding:12px 20px;font:inherit;font-weight:800;
cursor:pointer;border:var(--w-border,2px) solid var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);background:var(--accent,#f5c518);
color:var(--on-accent,#1a1d16)}
.whole-identity button.wi-quiet{background:#fff;color:var(--ink,#1a1d16)}
.whole-identity button[disabled]{opacity:.45;cursor:not-allowed}
.whole-identity .wi-ops{display:grid;gap:12px}
.whole-identity .wi-op{display:flex;flex-wrap:wrap;gap:12px;
align-items:center}
.whole-identity .wi-reason{font-size:14px;opacity:.85}
.whole-identity .wi-audit{font-size:14px;border-top:1px solid var(--ink,#1a1d16);
padding-top:12px}
.whole-identity .wi-msg{min-height:22px;font-weight:700}
.whole-identity :focus-visible{outline:3px solid var(--ink,#1a1d16);
outline-offset:2px}
""".strip()

_JS = r"""
(function () {
  "use strict";
  var CONFIG = __CONFIG__;
  function scopeMatches(granted, requested) {
    if (granted === null || granted === undefined || granted === "*") return true;
    if (requested === null || requested === undefined) return true;
    return granted === requested;
  }
  // Pure capability evaluation, mirroring whole.identity_ui
  // .capability_matrix. Display only: the runtime API re-checks
  // every operation against the person's live grant.
  function evaluate(config, nowSeconds) {
    var now = typeof nowSeconds === "number" ? nowSeconds : Date.now() / 1000;
    return (config.operations || []).map(function (op) {
      var entry = { name: op.name, label: op.label || op.name,
                    actor: op.actor || null, entity: op.entity || null,
                    allowed: false, reason: "" };
      if (!config.person) {
        entry.reason = "Sign in to use this operation.";
        return entry;
      }
      if (config.person.status && config.person.status !== "active") {
        entry.reason = "This person account is disabled.";
        return entry;
      }
      var covering = (config.grants || []).filter(function (g) {
        return scopeMatches(g.operation, op.name) &&
               scopeMatches(g.entity, op.entity || null) &&
               scopeMatches(g.product, config.product || null);
      });
      var live = covering.filter(function (g) {
        return !g.revoked &&
          !(g.expires_at !== null && g.expires_at !== undefined &&
            now >= g.expires_at);
      });
      if (live.length) {
        entry.allowed = true;
        entry.reason = "Covered by your capability grant.";
        entry.grant_id = live[0].id || null;
      } else if (covering.length && covering.every(function (g) { return g.revoked; })) {
        entry.reason = "Your grant for this operation was revoked.";
      } else if (covering.length) {
        entry.reason = "Your grant for this operation has expired.";
      } else if (op.actor && (config.roles || []).indexOf(op.actor) !== -1) {
        entry.reason = "Your " + op.actor + " role covers this operation, " +
          "but you hold no capability grant for it yet.";
      } else if (op.actor) {
        entry.reason = "Requires the " + op.actor + " role and a " +
          "capability grant you do not hold.";
      } else {
        entry.reason = "You hold no capability grant for this operation.";
      }
      return entry;
    });
  }
  function applyCapabilities(root, config) {
    var verdicts = evaluate(config);
    var buttons = root.querySelectorAll("[data-wi-operation]");
    var reasons = root.querySelectorAll("[data-wi-reason-for]");
    function findByAttr(nodes, attr, value) {
      for (var i = 0; i < nodes.length; i++) {
        if (nodes[i].getAttribute(attr) === value) return nodes[i];
      }
      return null;
    }
    verdicts.forEach(function (verdict) {
      var button = findByAttr(buttons, "data-wi-operation", verdict.name);
      var reason = findByAttr(reasons, "data-wi-reason-for", verdict.name);
      if (button) {
        button.disabled = !verdict.allowed;
        button.setAttribute("aria-disabled", String(!verdict.allowed));
        if (config.deniedMode === "hide") {
          button.hidden = !verdict.allowed;
        }
      }
      if (reason) {
        reason.textContent = verdict.allowed ? "" : verdict.reason;
        if (config.deniedMode === "hide") {
          reason.hidden = !verdict.allowed;
        }
      }
    });
    return verdicts;
  }
  function setSession(root, config, person) {
    config.person = person || null;
    var signedIn = root.querySelector("[data-wi-signed-in]");
    var signedOut = root.querySelector("[data-wi-signed-out]");
    if (signedIn) signedIn.hidden = !person;
    if (signedOut) signedOut.hidden = !!person;
    var nameEl = root.querySelector("[data-wi-person-name]");
    if (nameEl) {
      nameEl.textContent = person
        ? (person.display_name || person.person_id || "") : "";
    }
    applyCapabilities(root, config);
  }
  function message(root, text) {
    var el = root.querySelector("[data-wi-message]");
    if (el) el.textContent = text;
  }
  function api(config, path, options) {
    return fetch(config.apiBase + path, Object.assign(
      { headers: { "Content-Type": "application/json" } }, options || {}))
      .then(function (res) {
        return res.json().catch(function () { return {}; })
          .then(function (body) {
            if (!res.ok) {
              throw new Error(body.error || ("Request failed: " + res.status));
            }
            return body;
          });
      });
  }
  function signIn(root, config, personId) {
    // Passkey-shaped demo/test flow: challenge, then session. This
    // is NOT production WebAuthn (see the notice in the fragment).
    message(root, "Requesting a sign-in challenge (demo/test authenticator)...");
    return api(config, "/challenge", {
      method: "POST", body: JSON.stringify({ person_id: personId })
    }).then(function (challenge) {
      return api(config, "/session", {
        method: "POST",
        body: JSON.stringify({ challenge_id: challenge.challenge_id,
                               person_id: personId, demo: true })
      });
    }).then(function (session) {
      setSession(root, config, session.person || { person_id: personId });
      message(root, "Signed in (demo/test authenticator).");
      return session;
    }).catch(function (err) {
      message(root, "Sign-in failed: " + err.message);
      throw err;
    });
  }
  function signOut(root, config) {
    return api(config, "/person-sessions", { method: "DELETE" })
      .catch(function () { return {}; })
      .then(function () {
        config.grants = [];
        config.roles = [];
        setSession(root, config, null);
        message(root, "Signed out.");
      });
  }
  var WholeIdentity = { config: CONFIG, evaluate: evaluate,
                        applyCapabilities: applyCapabilities,
                        setSession: setSession, signIn: signIn,
                        signOut: signOut };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = WholeIdentity;
  }
  if (typeof window !== "undefined") {
    window.WholeIdentity = WholeIdentity;
  }
  if (typeof document !== "undefined") {
    var root = document.querySelector ? document.querySelector("[data-whole-identity]") : null;
    if (root) {
      applyCapabilities(root, CONFIG);
      var form = root.querySelector("[data-wi-signin-form]");
      if (form) {
        form.addEventListener("submit", function (event) {
          event.preventDefault();
          var input = root.querySelector("[data-wi-person-id]");
          signIn(root, CONFIG, input ? input.value.trim() : "")
            .catch(function () {});
        });
      }
      var out = root.querySelector("[data-wi-sign-out]");
      if (out) {
        out.addEventListener("click", function () {
          signOut(root, CONFIG);
        });
      }
    }
  }
})();
""".strip()



_PASSPHRASE_CSS = """
.whole-identity .wi-pass{border-top:1px solid var(--ink,#1a1d16);
padding-top:16px;display:grid;gap:12px}
.whole-identity .wi-pass h3{margin:0;font-size:18px}
.whole-identity .wi-pass .wi-warn{border:2px dashed var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);padding:12px;margin:0}
.whole-identity .wi-pass .wi-error{font-weight:800;margin:0}
.whole-identity .wi-pass .wi-strength{height:12px;border:2px solid var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);overflow:hidden;background:#fff}
.whole-identity .wi-pass .wi-strength-fill{height:100%;width:0;
background:var(--accent,#f5c518)}
.whole-identity .wi-pass .wi-recovery-key{font-family:monospace;
word-break:break-all;border:2px solid var(--ink,#1a1d16);
border-radius:var(--w-radius,12px);padding:12px;background:#fff}
.whole-identity .wi-pass .wi-check{display:flex;gap:10px;
align-items:flex-start;font-weight:600}
.whole-identity .wi-pass .wi-check input{width:auto;margin-top:4px}
""".strip()

_PASSPHRASE_JS = r"""
(function () {
  "use strict";
  var COMMON = ["password","password1","password123","12345678",
    "123456789","qwerty123","letmein123","changeme","whole123",
    "admin123","iloveyou","football","sunshine","princess","welcome1"];
  // Mirrors whole.app_crypto.passphrase_strength: a hint, not a proof.
  function strength(passphrase) {
    if (typeof WholeStorage !== "undefined" && WholeStorage.strength)
      return WholeStorage.strength(passphrase);
    var text = typeof passphrase === "string" ? passphrase : "";
    if (text.length < 8)
      return { score: 0, label: "too short", hints: [
        "Use at least 8 characters; a short sentence you can " +
        "remember is stronger than a short complex password."] };
    var score = 1, hints = [];
    if (text.length >= 12) score += 1;
    if (text.length >= 20) score += 1;
    var classes = 0;
    [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].forEach(function (re) {
      if (re.test(text)) classes += 1;
    });
    if (classes >= 3 && text.length >= 12) score += 1;
    if (COMMON.indexOf(text.toLowerCase()) !== -1)
      score = Math.min(score, 1);
    if (text.length < 12)
      hints.push("Longer is stronger: 12+ characters, ideally a phrase.");
    score = Math.max(1, Math.min(4, score));
    return { score: score,
             label: ["", "weak", "fair", "good", "strong"][score],
             hints: hints };
  }
  function emit(name, detail) {
    if (typeof document !== "undefined" &&
        typeof CustomEvent !== "undefined" && document.dispatchEvent)
      document.dispatchEvent(new CustomEvent(name, { detail: detail }));
  }
  function bind(root) {
    if (!root) return null;
    function q(sel) { return root.querySelector(sel); }
    var statusEl = q("[data-wp-status]"), errorEl = q("[data-wp-error]");
    var panels = { set: q("[data-wp-set]"), unlock: q("[data-wp-unlock]"),
                   unlocked: q("[data-wp-unlocked]") };
    function showError(text) {
      if (!errorEl) return;
      errorEl.textContent = text || "";
      errorEl.hidden = !text;
    }
    function setStatus(text) {
      if (statusEl) statusEl.textContent = text;
    }
    function storage() {
      return typeof WholeStorage !== "undefined" ? WholeStorage : null;
    }
    function refresh() {
      var store = storage();
      var state = store ? store.status().state : "not-configured";
      panels.set.hidden = state !== "unconfigured";
      panels.unlock.hidden = state !== "locked";
      panels.unlocked.hidden = state !== "unlocked";
      if (state === "unconfigured")
        setStatus("Encrypted storage is not set up yet. Set a " +
                  "passphrase; existing records on this device " +
                  "will be encrypted.");
      else if (state === "locked")
        setStatus("Records are encrypted and locked. Enter your " +
                  "passphrase to unlock them.");
      else if (state === "unlocked")
        setStatus("Records are unlocked on this device. Lock when " +
                  "you step away.");
      else if (state === "corrupt-meta") {
        panels.set.hidden = panels.unlock.hidden =
          panels.unlocked.hidden = true;
        showError("Encrypted-storage metadata is damaged. Nothing " +
                  "was overwritten. Restore from backup, or clear " +
                  "site data knowing that deletes the records.");
        setStatus("Encrypted storage needs attention.");
      } else {
        panels.set.hidden = panels.unlock.hidden =
          panels.unlocked.hidden = true;
        showError("Encrypted storage script is not loaded or not " +
                  "configured, so records stay locked. Serve over " +
                  "https or localhost and embed the storage snippet " +
                  "before this fragment.");
        setStatus("Encrypted storage unavailable.");
      }
      return state;
    }
    function wireStrength(inputSel, meterSel, textSel) {
      var input = q(inputSel), meter = q(meterSel), text = q(textSel);
      if (!input || !meter || !text) return;
      input.addEventListener("input", function () {
        var verdict = strength(input.value);
        meter.setAttribute("aria-valuenow", String(verdict.score));
        meter.setAttribute("aria-valuetext",
                           verdict.label + " passphrase");
        var fill = meter.querySelector("[data-wp-strength-fill]");
        if (fill) fill.style.width = (verdict.score * 25) + "%";
        text.textContent = input.value
          ? "Passphrase strength: " + verdict.label + ". " +
            verdict.hints.join(" ")
          : "";
      });
    }
    wireStrength("[data-wp-set-pass]", "[data-wp-set-meter]",
                 "[data-wp-set-strength]");
    wireStrength("[data-wp-change-new]", "[data-wp-change-meter]",
                 "[data-wp-change-strength]");
    function clearInputs() {
      root.querySelectorAll("input[type='password']").forEach(
        function (input) { input.value = ""; });
    }
    function showRecoveryKey(key) {
      var box = q("[data-wp-recovery-box]");
      var code = q("[data-wp-recovery-key]");
      if (!box || !code) return;
      code.textContent = key;
      box.hidden = false;
      var done = q("[data-wp-recovery-saved]");
      if (done) done.focus();
    }
    function guard(promise, eventName, doneMessage) {
      showError("");
      return promise.then(function (result) {
        clearInputs(); refresh();
        if (doneMessage) setStatus(doneMessage);
        if (result && result.recoveryKey)
          showRecoveryKey(result.recoveryKey);
        if (result && result.recoveryInvalidated)
          showError("Passphrase changed. Your old recovery key no " +
                    "longer works; create a new one below if you " +
                    "want recovery.");
        if (result && result.corruptParts &&
            result.corruptParts.length)
          showError("Some stored parts are damaged and were " +
                    "preserved untouched: " +
                    result.corruptParts.join(", ") + ".");
        emit(eventName, result || {});
        return result;
      }).catch(function (err) {
        clearInputs(); refresh();
        showError(err && err.message ? err.message : String(err));
        emit("whole:storage-error",
             { code: err && err.code, message: err && err.message });
        throw err;
      });
    }
    var setForm = q("[data-wp-set-form]");
    if (setForm) setForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var pass = q("[data-wp-set-pass]").value;
      if (pass !== q("[data-wp-set-confirm]").value) {
        showError("Passphrases do not match."); return;
      }
      var recovery = q("[data-wp-set-recovery]");
      guard(storage().setup(pass,
              { recovery: !!(recovery && recovery.checked) }),
            "whole:storage-unlocked",
            "Passphrase set and records encrypted on this device.")
        .catch(function () {});
    });
    var unlockForm = q("[data-wp-unlock-form]");
    if (unlockForm) unlockForm.addEventListener("submit",
      function (event) {
        event.preventDefault();
        guard(storage().unlock(q("[data-wp-unlock-pass]").value),
              "whole:storage-unlocked", "Records unlocked.")
          .catch(function () {});
      });
    var recoveryButton = q("[data-wp-recovery-unlock]");
    if (recoveryButton) recoveryButton.addEventListener("click",
      function () {
        var input = q("[data-wp-recovery-input]");
        guard(storage().unlockWithRecoveryKey(input.value),
              "whole:storage-unlocked",
              "Records unlocked with your recovery key. Consider " +
              "changing the passphrase if it was forgotten.")
          .then(function () { input.value = ""; })
          .catch(function () {});
      });
    var lockButton = q("[data-wp-lock]");
    if (lockButton) lockButton.addEventListener("click", function () {
      guard(storage().lock(), "whole:storage-locked",
            "Records locked. The key and decrypted records were " +
            "dropped from memory.").catch(function () {});
    });
    var changeForm = q("[data-wp-change-form]");
    if (changeForm) changeForm.addEventListener("submit",
      function (event) {
        event.preventDefault();
        var next = q("[data-wp-change-new]").value;
        if (next !== q("[data-wp-change-confirm]").value) {
          showError("New passphrases do not match."); return;
        }
        var recoveryInput = q("[data-wp-change-recovery]");
        var opts = {};
        if (recoveryInput && recoveryInput.value.trim())
          opts.recoveryKey = recoveryInput.value.trim();
        guard(storage().changePassphrase(
                q("[data-wp-change-current]").value, next, opts),
              "whole:storage-passphrase-changed",
              "Passphrase changed; every record was re-encrypted.")
          .then(function () {
            if (recoveryInput) recoveryInput.value = "";
          }).catch(function () {});
      });
    var createForm = q("[data-wp-create-recovery-form]");
    if (createForm) createForm.addEventListener("submit",
      function (event) {
        event.preventDefault();
        guard(storage().createRecoveryKey(
                q("[data-wp-create-recovery-pass]").value),
              "whole:storage-recovery-created",
              "Recovery key created. Save it now; it is shown once " +
              "and any previous recovery key no longer works.")
          .catch(function () {});
      });
    var savedButton = q("[data-wp-recovery-saved]");
    if (savedButton) savedButton.addEventListener("click", function () {
      var box = q("[data-wp-recovery-box]");
      var code = q("[data-wp-recovery-key]");
      if (code) code.textContent = "";
      if (box) box.hidden = true;
      setStatus("Recovery key hidden. Keep your saved copy somewhere " +
                "safe and separate from this device.");
    });
    refresh();
    return { refresh: refresh, strength: strength };
  }
  var WholePassphraseUI = { strength: strength, bind: bind };
  if (typeof module !== "undefined" && module.exports) {
    if (typeof module.exports === "object")
      module.exports.WholePassphraseUI = WholePassphraseUI;
    else module.exports = WholePassphraseUI;
  }
  if (typeof window !== "undefined")
    window.WholePassphraseUI = WholePassphraseUI;
  if (typeof document !== "undefined" && document.querySelector)
    bind(document.querySelector("[data-wp-root]"));
})();
""".strip()


def _passphrase_html(uid):
    """Passphrase UX markup; state panels are revealed by the JS
    from ``WholeStorage.status()``. With JS disabled nothing here
    can unlock anything, and the noscript note says so."""
    return f"""<div class="wi-pass" data-wp-root>
<h3>Encrypted storage</h3>
<p class="wi-warn" id="{uid}-wp-warning" data-wp-warning>{_esc(PASSPHRASE_WARNING)}</p>
<p class="wi-msg" data-wp-status role="status" aria-live="polite">Checking encrypted storage…</p>
<p class="wi-error" data-wp-error role="alert" hidden></p>
<noscript><p>Encrypted storage needs JavaScript and WebCrypto (https or localhost). Records stay locked without it.</p></noscript>
<div data-wp-set hidden>
<form data-wp-set-form>
<label for="{uid}-wp-set-pass">Set a passphrase</label>
<input id="{uid}-wp-set-pass" data-wp-set-pass type="password" autocomplete="new-password" required aria-describedby="{uid}-wp-warning {uid}-wp-set-strength">
<div class="wi-strength" data-wp-set-meter role="meter" aria-label="Passphrase strength" aria-valuemin="0" aria-valuemax="4" aria-valuenow="0" aria-valuetext="no passphrase yet"><div class="wi-strength-fill" data-wp-strength-fill></div></div>
<p class="wi-meta" id="{uid}-wp-set-strength" data-wp-set-strength aria-live="polite"></p>
<label for="{uid}-wp-set-confirm">Confirm passphrase</label>
<input id="{uid}-wp-set-confirm" data-wp-set-confirm type="password" autocomplete="new-password" required>
<label class="wi-check"><input type="checkbox" data-wp-set-recovery> Create a recovery key (shown once; save it somewhere safe and separate from this device)</label>
<button type="submit">Set passphrase and encrypt records</button>
</form>
</div>
<div data-wp-unlock hidden>
<form data-wp-unlock-form>
<label for="{uid}-wp-unlock-pass">Passphrase</label>
<input id="{uid}-wp-unlock-pass" data-wp-unlock-pass type="password" autocomplete="current-password" required aria-describedby="{uid}-wp-warning">
<button type="submit">Unlock records</button>
</form>
<details>
<summary>Forgot your passphrase?</summary>
<p class="wi-meta">There is no reset. A recovery key you saved earlier is the only other way in; without either, the records cannot be recovered.</p>
<label for="{uid}-wp-recovery-input">Recovery key</label>
<input id="{uid}-wp-recovery-input" data-wp-recovery-input type="text" autocomplete="off" autocapitalize="off" spellcheck="false">
<button type="button" class="wi-quiet" data-wp-recovery-unlock>Unlock with recovery key</button>
</details>
</div>
<div data-wp-unlocked hidden>
<p class="wi-meta">Unlocked on this device. Locking drops the key and decrypted records from memory; saved records stay encrypted.</p>
<button type="button" class="wi-quiet" data-wp-lock>Lock records</button>
<form data-wp-change-form>
<label for="{uid}-wp-change-current">Current passphrase</label>
<input id="{uid}-wp-change-current" data-wp-change-current type="password" autocomplete="current-password" required>
<label for="{uid}-wp-change-new">New passphrase</label>
<input id="{uid}-wp-change-new" data-wp-change-new type="password" autocomplete="new-password" required aria-describedby="{uid}-wp-change-strength">
<div class="wi-strength" data-wp-change-meter role="meter" aria-label="New passphrase strength" aria-valuemin="0" aria-valuemax="4" aria-valuenow="0" aria-valuetext="no passphrase yet"><div class="wi-strength-fill" data-wp-strength-fill></div></div>
<p class="wi-meta" id="{uid}-wp-change-strength" data-wp-change-strength aria-live="polite"></p>
<label for="{uid}-wp-change-confirm">Confirm new passphrase</label>
<input id="{uid}-wp-change-confirm" data-wp-change-confirm type="password" autocomplete="new-password" required>
<label for="{uid}-wp-change-recovery">Recovery key (optional; enter it to keep recovery working after the change, otherwise the old key stops working)</label>
<input id="{uid}-wp-change-recovery" data-wp-change-recovery type="text" autocomplete="off" autocapitalize="off" spellcheck="false">
<button type="submit">Change passphrase and re-encrypt records</button>
</form>
<form data-wp-create-recovery-form>
<label for="{uid}-wp-create-recovery-pass">Passphrase (to create a recovery key)</label>
<input id="{uid}-wp-create-recovery-pass" data-wp-create-recovery-pass type="password" autocomplete="current-password" required>
<p class="wi-meta">Creating a recovery key replaces any previous one. The new key is shown once and is never stored by this app.</p>
<button type="submit" class="wi-quiet">Create recovery key</button>
</form>
</div>
<div data-wp-recovery-box hidden>
<p class="wi-warn"><strong>Save this recovery key now.</strong> It is shown once, is not stored by this app, and is the only way back in if you forget your passphrase. Anyone with this key can unlock your records.</p>
<p class="wi-recovery-key" data-wp-recovery-key aria-label="Recovery key, shown once"></p>
<button type="button" data-wp-recovery-saved>I saved it — hide the key</button>
</div>
</div>"""


def passphrase_fragment(product="app"):
    """Standalone passphrase UX ``{html, css, js}``.

    ``identity_fragment(encrypt_storage=True)`` embeds this inside
    the identity section; use this directly only where the identity
    fragment is not rendered. Either way the coordinator must embed
    ``whole.storage_js.storage_js_snippet(product, parts)`` BEFORE
    this JS, and gate record rendering on the
    ``whole:storage-unlocked`` event / ``WholeStorage.isUnlocked()``.
    """
    uid = re.sub(r"[^A-Za-z0-9_-]", "-", f"wi-{product}")[:48] or "wi"
    return {"html": _passphrase_html(uid), "css": _PASSPHRASE_CSS,
            "js": _PASSPHRASE_JS}


def _config_json(config):
    return (json.dumps(config, ensure_ascii=False)
            .replace("<", "\\u003c").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))


def identity_fragment(*, product, operations, person=None, roles=(),
                      grants=(), session=None, audit_identity=None,
                      skin=None, api_base="/api/identity",
                      denied_mode="disable", now=None,
                      encrypt_storage=False):
    """Build the identity fragment.

    Returns ``{html, css, js, config, matrix}`` -- embed ``css`` in a
    ``<style>``, ``html`` in the body, ``js`` in a ``<script>`` (or
    use :func:`render_identity_fragment` for the combined string).
    ``person``/``roles``/``grants`` describe the current session as
    the server knows it; ``audit_identity`` is a stamp dict from
    ``whole.identity.stamp_identity`` to display. ``denied_mode`` is
    ``"disable"`` (default: visible, disabled, reason shown) or
    ``"hide"`` (denied operations hidden, reason kept in config).
    ``encrypt_storage=True`` embeds the passphrase UX (set / unlock /
    change / lock / recovery key) driven by the
    ``whole.storage_js`` singleton; the coordinator must embed
    ``storage_js_snippet(product, parts)`` before this fragment's JS
    and must not render records until ``whole:storage-unlocked``.
    """
    if denied_mode not in ("disable", "hide"):
        raise ValueError("denied_mode must be 'disable' or 'hide'")
    if skin is not None and not _SKIN_RE.match(str(skin)):
        raise ValueError(f"invalid skin name {skin!r}")
    product = str(product)
    matrix = capability_matrix(person, operations, roles=roles,
                               grants=grants, product=product, now=now)
    safe_person = None
    if person:
        safe_person = {
            "person_id": person.get("person_id"),
            "display_name": person.get("display_name"),
            "status": person.get("status", "active"),
        }
    safe_grants = [{
        "id": g.get("id"), "operation": g.get("operation"),
        "entity": g.get("entity"), "product": g.get("product"),
        "revoked": bool(g.get("revoked")),
        "expires_at": g.get("expires_at"),
    } for g in grants or ()]
    config = {
        "product": product,
        "apiBase": str(api_base),
        "deniedMode": denied_mode,
        "person": safe_person,
        "roles": [str(r) for r in roles or ()],
        "grants": safe_grants,
        "operations": [{"name": m["name"], "label": m["label"],
                        "actor": m["actor"], "entity": m["entity"]}
                       for m in matrix],
        "demoNotice": DEMO_NOTICE,
        "encryptStorage": bool(encrypt_storage),
    }
    uid = re.sub(r"[^A-Za-z0-9_-]", "-",
                 f"wi-{product}")[:48] or "wi"
    signed_in = bool(person)
    ops_html = []
    for m in matrix:
        disabled = "" if m["allowed"] else " disabled"
        hidden = ' hidden' if (denied_mode == "hide"
                               and not m["allowed"]) else ""
        reason = "" if m["allowed"] else m["reason"]
        reason_hidden = hidden
        ops_html.append(
            f'<div class="wi-op">'
            f'<button type="button" data-wi-operation="{_esc(m["name"])}"'
            f' aria-disabled="{str(not m["allowed"]).lower()}"'
            f'{disabled}{hidden}>{_esc(m["label"])}</button>'
            f'<span class="wi-reason" data-wi-reason-for="{_esc(m["name"])}"'
            f'{reason_hidden}>{_esc(reason)}</span></div>')
    roles_text = ", ".join(str(r) for r in roles or ()) or "no roles"
    session_text = ""
    if session:
        session_text = (f'Session {session.get("session_id", "")} · '
                        f'{session.get("auth_method", "")}')
    audit_html = ""
    if audit_identity:
        audit_html = (
            '<div class="wi-audit" data-wi-audit-identity>'
            f'Audit identity: person '
            f'{_esc(audit_identity.get("person_id"))}'
            f' · role {_esc(audit_identity.get("actor_role") or "—")}'
            f' · grant {_esc(audit_identity.get("grant_id") or "—")}'
            f' · product {_esc(audit_identity.get("product") or product)}'
            '</div>')
    skin_attr = f' data-skin="{_esc(skin)}"' if skin else ""
    html_fragment = f"""<section class="whole-identity" data-whole-identity{skin_attr} aria-label="Identity for {_esc(product)}">
<h2>Identity</h2>
<p class="wi-demo" data-wi-demo-notice>{_esc(DEMO_NOTICE)}</p>
<div data-wi-signed-out{'' if not signed_in else ' hidden'}>
<form data-wi-signin-form>
<label for="{uid}-person">Person ID</label>
<input id="{uid}-person" data-wi-person-id name="person_id" autocomplete="username" required>
<button type="submit">Sign in (demo/test authenticator)</button>
</form>
</div>
<div data-wi-signed-in{'' if signed_in else ' hidden'}>
<div class="wi-session">
<span>Signed in as <span class="wi-person" data-wi-person-name>{_esc((person or {}).get('display_name') or (person or {}).get('person_id') or '')}</span>
<span class="wi-meta">({_esc((person or {}).get('person_id') or '')} · {_esc(roles_text)})</span></span>
<button type="button" class="wi-quiet" data-wi-sign-out>Sign out</button>
</div>
{f'<p class="wi-meta" data-wi-session>{_esc(session_text)}</p>' if session_text else ''}
</div>
{_passphrase_html(uid) if encrypt_storage else ''}
<div class="wi-ops" data-wi-operations>
{''.join(ops_html)}
</div>
{audit_html}
<p class="wi-msg" data-wi-message role="status" aria-live="polite"></p>
</section>"""
    css = _CSS + ("\n" + _PASSPHRASE_CSS if encrypt_storage else "")
    js = _JS.replace("__CONFIG__", _config_json(config))
    if encrypt_storage:
        js = js + "\n" + _PASSPHRASE_JS
    return {"html": html_fragment, "css": css, "js": js,
            "config": config, "matrix": matrix}


def render_identity_fragment(**kwargs):
    """Combined ``<style>`` + HTML + ``<script>`` fragment string."""
    fragment = identity_fragment(**kwargs)
    return (f"<style>\n{fragment['css']}\n</style>\n"
            f"{fragment['html']}\n"
            f"<script>\n{fragment['js']}\n</script>")
