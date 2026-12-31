"""Whole v0.9 Lane 3: encrypted storage wiring.

Browser layer (whole/storage_js.py STORAGE_JS) exercised under Node
``vm`` with a fake localStorage and Node's WebCrypto -- the DOM
harness pattern from whole/browser_verify.py, narrowed to storage:
no real browser, no layout, but the actual shipped JS, real
PBKDF2/AES-GCM, and envelope cross-checks against Python
``decrypt_json`` in both directions. If Node is unavailable the JS
string-contract tests and Python envelope tests still run and the
Node class skips (reported, never silently counted as a pass).
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from whole.app_crypto import decrypt_json, encrypt_json, is_envelope
from whole.identity_ui import (
    PASSPHRASE_WARNING, identity_fragment, passphrase_fragment)
from whole.storage_js import (
    STORAGE_JS, build_meta, check_meta_passphrase, classify_raw,
    decrypt_parts, encrypt_parts, migrate_plaintext, parse_meta,
    passphrase_strength, rotate_parts, storage_js_snippet)

PASS = "correct horse battery staple"
NEW_PASS = "a brand new passphrase phrase"
FAST = 100_000  # encrypt-side floor; production default is 600k
SECRET = "SecretAdaRecord"


class PythonHelpersTest(unittest.TestCase):
    def test_encrypt_decrypt_parts_shared_salt(self):
        values = {"Item": [{"_id": "1", "name": SECRET}],
                  "audit": [{"message": "hi"}]}
        envelopes = encrypt_parts(PASS, values, iterations=FAST)
        self.assertEqual(envelopes["Item"]["salt"],
                         envelopes["audit"]["salt"])
        self.assertNotEqual(envelopes["Item"]["iv"],
                            envelopes["audit"]["iv"])
        for envelope in envelopes.values():
            self.assertTrue(is_envelope(envelope))
            self.assertNotIn(SECRET, json.dumps(envelope))
        back, corrupt = decrypt_parts(PASS, envelopes)
        self.assertEqual((back, corrupt), (values, []))
        back, corrupt = decrypt_parts("wrong passphrase entirely",
                                      envelopes)
        self.assertEqual((back, corrupt), ({}, ["Item", "audit"]))

    def test_rotate_parts_all_or_nothing(self):
        envelopes = encrypt_parts(PASS, {"Item": [1, 2]},
                                  iterations=FAST)
        rotated = rotate_parts(PASS, NEW_PASS, envelopes,
                               iterations=FAST)
        self.assertEqual(decrypt_json(NEW_PASS, rotated["Item"]), [1, 2])
        with self.assertRaises(ValueError):
            decrypt_json(PASS, rotated["Item"])
        tampered = dict(envelopes)
        bad = dict(envelopes["Item"])
        bad["ct"] = bad["ct"][:-4] + "AAAA"
        tampered["audit"] = bad
        with self.assertRaises(ValueError) as ctx:
            rotate_parts(PASS, NEW_PASS, tampered, iterations=FAST)
        self.assertIn("audit", str(ctx.exception))

    def test_migrate_plaintext_classifies_every_part(self):
        envelope = encrypt_json(PASS, [9], iterations=FAST)
        raw = {"Item": json.dumps([{"name": SECRET}]),
               "audit": json.dumps(envelope),   # ciphertext, refuse
               "queue": "{not json"}
        envelopes, corrupt = migrate_plaintext(PASS, raw,
                                               iterations=FAST)
        self.assertEqual(sorted(envelopes), ["Item"])
        self.assertEqual(corrupt, ["audit", "queue"])
        self.assertEqual(decrypt_json(PASS, envelopes["Item"]), 
                         [{"name": SECRET}])
        self.assertEqual(classify_raw(None), "missing")
        self.assertEqual(classify_raw("[1]"), "plaintext")
        self.assertEqual(classify_raw(json.dumps(envelope)), "envelope")
        self.assertEqual(classify_raw("{"), "corrupt")

    def test_build_parse_meta_and_verifier(self):
        meta, envelopes = build_meta(
            PASS, {"Item": [{"name": SECRET}]}, iterations=FAST,
            product="Shop")
        self.assertEqual(parse_meta(json.dumps(meta)), meta)
        self.assertTrue(check_meta_passphrase(PASS, meta))
        self.assertFalse(check_meta_passphrase(NEW_PASS, meta))
        self.assertEqual(meta["parts"], ["Item"])
        self.assertIsNone(meta["recovery"])
        self.assertNotIn(SECRET, json.dumps(meta))
        self.assertEqual(envelopes["Item"]["salt"], meta["salt"])
        for bad in ["{nope", "{}", json.dumps(dict(meta, v=2)),
                    json.dumps(dict(meta, verifier={"x": 1})),
                    json.dumps(dict(meta, salt="AA=="))]:
            with self.assertRaises(ValueError, msg=bad[:40]):
                parse_meta(bad)

    def test_strength_hint(self):
        self.assertEqual(passphrase_strength("short")["score"], 0)
        self.assertEqual(passphrase_strength("password123")["label"],
                         "weak")
        self.assertGreaterEqual(
            passphrase_strength(PASS)["score"], 3)


class SnippetContractTest(unittest.TestCase):
    def test_snippet_contract(self):
        for needle in ["createWholeEncryptedStorage", "WholeStorage",
                       "PBKDF2", "AES-GCM", "600000",
                       "wrong_passphrase", "quota_exceeded",
                       "corrupt_part", "__staging__", "__crypto__",
                       "unlockWithRecoveryKey", "changePassphrase",
                       "hasKeyInMemory"]:
            self.assertIn(needle, STORAGE_JS)
        # Passphrase/key are never written to storage by the snippet.
        self.assertNotIn("setItem(keyFor", STORAGE_JS)
        snippet = storage_js_snippet("Shop", ["Item", "audit"])
        self.assertIn('WholeStorage.configure({"product": "Shop"',
                      snippet)
        evil = storage_js_snippet('x</script><script>alert(1)',
                                  ["Item"])
        self.assertNotIn("</script>", evil)
        with self.assertRaises(ValueError):
            storage_js_snippet("Shop", ["__crypto__"])
        with self.assertRaises(ValueError):
            storage_js_snippet("Shop", ["Item"], iterations=1000)


class IdentityPassphraseUiTest(unittest.TestCase):
    def fragment(self, **overrides):
        kwargs = dict(product="Shop",
                      operations=[{"name": "Pay", "actor": "Owner"}],
                      encrypt_storage=True)
        kwargs.update(overrides)
        return identity_fragment(**kwargs)

    def test_encrypt_storage_off_by_default(self):
        frag = identity_fragment(product="Shop", operations=[])
        self.assertNotIn("data-wp-root", frag["html"])
        self.assertFalse(frag["config"]["encryptStorage"])

    def test_passphrase_ux_markup_and_aria(self):
        frag = self.fragment()
        html, js = frag["html"], frag["js"]
        self.assertTrue(frag["config"]["encryptStorage"])
        for needle in ["data-wp-root", "data-wp-set-form",
                       "data-wp-unlock-form", "data-wp-change-form",
                       "data-wp-lock", "data-wp-recovery-unlock",
                       "data-wp-create-recovery-form",
                       'autocomplete="new-password"',
                       'autocomplete="current-password"',
                       'role="meter"', 'aria-valuemax="4"',
                       'role="status"', 'aria-live="polite"',
                       'role="alert"', "<noscript>",
                       "no reset", "shown once"]:
            self.assertIn(needle, html)
        self.assertIn(PASSPHRASE_WARNING, html)
        self.assertIn("cannot be recovered", html)
        for needle in ["WholeStorage", "whole:storage-unlocked",
                       "whole:storage-locked",
                       "whole:storage-passphrase-changed",
                       "textContent"]:
            self.assertIn(needle, js)
        self.assertNotIn("innerHTML", js)

    def test_standalone_passphrase_fragment(self):
        frag = passphrase_fragment("Shop")
        self.assertIn("data-wp-root", frag["html"])
        self.assertIn("WholePassphraseUI", frag["js"])


DRIVER = r"""
const fs = require("fs"), vm = require("vm");
const snippet = fs.readFileSync(process.argv[2], "utf8");
const identityJs = fs.readFileSync(process.argv[3], "utf8");
const seed = JSON.parse(fs.readFileSync(process.argv[4], "utf8"));
const checks = {}, details = {};
function check(name, cond, detail) {
  checks[name] = !!cond;
  if (!cond) details[name] = String(detail || "failed");
}
class FakeStorage {
  constructor() { this.map = new Map(); this.cap = Infinity; }
  get length() { return this.map.size; }
  key(i) { const k = [...this.map.keys()][i]; return k === undefined ? null : k; }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) {
    v = String(v);
    let total = k.length + v.length;
    for (const [ek, ev] of this.map) if (ek !== k) total += ek.length + ev.length;
    if (total > this.cap) {
      const e = new Error("quota"); e.name = "QuotaExceededError"; throw e;
    }
    this.map.set(k, v);
  }
  removeItem(k) { this.map.delete(k); }
  snapshot() { return JSON.stringify([...this.map.entries()].sort()); }
  bytes() { let n = 0; for (const [k, v] of this.map) n += k.length + v.length; return n; }
  allText() { return [...this.map.values()].join("\n"); }
}
function loadSnippet() {
  const sandbox = { console, crypto, TextEncoder, TextDecoder,
                    atob, btoa, setTimeout, clearTimeout };
  sandbox.globalThis = sandbox; sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(snippet, sandbox);
  return sandbox;
}
function make(sandbox, fake, product) {
  return sandbox.createWholeEncryptedStorage(
    { product, storage: fake, parts: ["Item", "audit", "queue"],
      iterations: 100000 });
}
const PASS = "correct horse battery staple";
const NEW = "a brand new passphrase phrase";
const out = { checks, details, exported: {} };

(async () => {
  // 1. setup migrates plaintext; no plaintext at rest; lock clears;
  //    reload + unlock decrypts.
  {
    const fake = new FakeStorage();
    fake.setItem("whole:Shop:Item",
      JSON.stringify([{_id: "1", name: "SecretAdaRecord"}]));
    const box = loadSnippet();
    const s = make(box, fake, "Shop");
    check("initial_unconfigured", s.status().state === "unconfigured");
    check("initial_plaintext_seen",
          s.status().plaintextParts.includes("Item"));
    let lockedCode = null;
    try { s.load("Item", []); } catch (e) { lockedCode = e.code; }
    check("load_before_setup_fails_closed",
          lockedCode === "not_configured", lockedCode);
    const setup = await s.setup(PASS, { recovery: true });
    check("setup_migrated", setup.migratedParts.includes("Item"));
    check("setup_recovery_key_shape",
          /^whole-recovery-v1\./.test(setup.recoveryKey || ""));
    check("no_plaintext_at_rest",
          !fake.allText().includes("SecretAdaRecord"));
    await s.save("audit", [{ message: "hello secret note" }]);
    check("no_plaintext_after_save",
          !fake.allText().includes("hello secret note"));
    check("load_cache", s.load("Item", [])[0].name === "SecretAdaRecord");
    out.exported.jsEnvelope = JSON.parse(fake.getItem("whole:Shop:Item"));
    await s.lock();
    check("lock_clears_key", s.status().hasKeyInMemory === false &&
          s.status().state === "locked");
    let code = null;
    try { s.load("Item", []); } catch (e) { code = e.code; }
    check("load_locked_throws", code === "locked", code);
    code = null;
    try { s.save("Item", []); } catch (e) { code = e.code; }
    check("save_locked_throws", code === "locked", code);

    // 2. wrong passphrase: rejected, ciphertext byte-identical.
    const before = fake.snapshot();
    const box2 = loadSnippet();
    const s2 = make(box2, fake, "Shop");
    code = null;
    try { await s2.unlock("wrong passphrase entirely"); }
    catch (e) { code = e.code; }
    check("wrong_passphrase_rejected", code === "wrong_passphrase", code);
    check("wrong_passphrase_preserves_ciphertext",
          fake.snapshot() === before);
    check("still_locked_after_wrong", !s2.isUnlocked());

    // recovery unlock, then rotation invalidates recovery.
    const rec = await s2.unlockWithRecoveryKey(setup.recoveryKey);
    check("recovery_unlock", rec.viaRecovery === true &&
          s2.load("audit", [])[0].message === "hello secret note");
    const change = await s2.changePassphrase(PASS, NEW);
    check("rotation_recovery_invalidated",
          change.recoveryInvalidated === true);
    check("rotation_staging_cleaned",
          ![...fake.map.keys()].some(k => k.includes("__staging__")));
    await s2.lock();
    code = null;
    try { await s2.unlock(PASS); } catch (e) { code = e.code; }
    check("old_passphrase_fails_after_rotation",
          code === "wrong_passphrase", code);
    code = null;
    try { await s2.unlockWithRecoveryKey(setup.recoveryKey); }
    catch (e) { code = e.code; }
    check("old_recovery_fails_after_rotation",
          code === "no_recovery", code);
    await s2.unlock(NEW);
    check("new_passphrase_works",
          s2.load("Item", [])[0].name === "SecretAdaRecord");
    let changeCode = null;
    try { await s2.changePassphrase(PASS, "yet another passphrase"); }
    catch (e) { changeCode = e.code; }
    check("change_wrong_current_while_unlocked_refused",
          changeCode === "wrong_passphrase" && s2.isUnlocked(),
          changeCode);
    // createRecoveryKey replaces + wrong passphrase refused.
    code = null;
    try { await s2.createRecoveryKey(PASS); } catch (e) { code = e.code; }
    check("create_recovery_wrong_pass_refused",
          code === "wrong_passphrase", code);
    const created = await s2.createRecoveryKey(NEW);
    await s2.lock();
    await s2.unlockWithRecoveryKey(
      created.recoveryKey.toLowerCase());
    check("created_recovery_unlocks", s2.isUnlocked());
  }

  // 3. rotation keeping recovery via presented key.
  {
    const fake = new FakeStorage();
    const s = make(loadSnippet(), fake, "Keep");
    const setup = await s.setup(PASS, { recovery: true });
    await s.save("Item", [{ name: "KeepMe" }]);
    const change = await s.changePassphrase(PASS, NEW,
      { recoveryKey: setup.recoveryKey });
    check("rotation_recovery_rewrapped",
          change.recoveryRewrapped === true &&
          change.recoveryInvalidated === false);
    await s.lock();
    await s.unlockWithRecoveryKey(setup.recoveryKey);
    check("rewrapped_recovery_unlocks_new_pass",
          s.load("Item", [])[0].name === "KeepMe");
  }

  // 4. quota: save rejects, cache+dirty held, flush after freeing.
  {
    const fake = new FakeStorage();
    const s = make(loadSnippet(), fake, "Quota");
    await s.setup(PASS);
    await s.save("Item", [{ name: "small" }]);
    fake.cap = fake.bytes() + 10;
    let code = null;
    try { await s.save("Item", [{ name: "x".repeat(500) }]); }
    catch (e) { code = e.code; }
    check("quota_save_rejected", code === "quota_exceeded", code);
    check("quota_dirty_held",
          s.status().dirtyParts.includes("Item"));
    check("quota_cache_kept", s.load("Item", [])[0].name.length === 500);
    let lockCode = null;
    try { await s.lock(); } catch (e) { lockCode = e.code; }
    check("lock_refuses_dirty", lockCode === "quota_exceeded" &&
          s.isUnlocked(), lockCode);
    fake.cap = Infinity;
    await s.flush();
    check("flush_after_freeing", s.status().dirtyParts.length === 0);
    await s.lock();
    const s2 = make(loadSnippet(), fake, "Quota");
    await s2.unlock(PASS);
    check("quota_value_persisted",
          s2.load("Item", [])[0].name.length === 500);
    // rotation quota during staging leaves old passphrase working.
    fake.cap = fake.bytes() + 10;
    code = null;
    try { await s2.changePassphrase(PASS, NEW); }
    catch (e) { code = e.code; }
    check("rotation_quota_rejected", code === "quota_exceeded", code);
    check("rotation_quota_staging_cleaned",
          ![...fake.map.keys()].some(k => k.includes("__staging__")));
    fake.cap = Infinity;
    await s2.lock();
    await s2.unlock(PASS);
    check("old_pass_works_after_failed_rotation", s2.isUnlocked());
  }

  // 5. corrupt part: healthy unlock, preserved, save refused, discard.
  {
    const fake = new FakeStorage();
    const s = make(loadSnippet(), fake, "Corrupt");
    await s.setup(PASS);
    await s.save("Item", [{ name: "Healthy" }]);
    await s.save("audit", [{ message: "doomed" }]);
    await s.lock();
    const env = JSON.parse(fake.getItem("whole:Corrupt:audit"));
    env.ct = (env.ct[0] === "A" ? "B" : "A") + env.ct.slice(1);
    fake.setItem("whole:Corrupt:audit", JSON.stringify(env));
    const corruptRaw = fake.getItem("whole:Corrupt:audit");
    const s2 = make(loadSnippet(), fake, "Corrupt");
    const result = await s2.unlock(PASS);
    check("corrupt_unlock_healthy_parts",
          result.corruptParts.includes("audit") &&
          s2.load("Item", [])[0].name === "Healthy");
    check("corrupt_raw_preserved",
          fake.getItem("whole:Corrupt:audit") === corruptRaw);
    let code = null;
    try { s2.load("audit", []); } catch (e) { code = e.code; }
    check("corrupt_load_throws", code === "corrupt_part", code);
    code = null;
    try { s2.save("audit", []); } catch (e) { code = e.code; }
    check("corrupt_save_refused", code === "corrupt_part", code);
    code = null;
    try { await s2.changePassphrase(PASS, NEW); }
    catch (e) { code = e.code; }
    check("corrupt_rotation_refused", code === "corrupt_parts", code);
    code = null;
    try { s2.discardCorruptPart("audit", {}); }
    catch (e) { code = e.code; }
    check("discard_needs_confirm",
          code === "confirmation_required", code);
    await s2.discardCorruptPart("audit", { confirm: true });
    await s2.save("audit", [{ message: "fresh" }]);
    check("save_after_discard",
          s2.load("audit", [])[0].message === "fresh");
    // corrupt meta fails closed, parts untouched.
    await s2.lock();
    const itemRaw = fake.getItem("whole:Corrupt:Item");
    fake.setItem("whole:Corrupt:__crypto__", "{damaged");
    const s3 = make(loadSnippet(), fake, "Corrupt");
    check("corrupt_meta_status", s3.status().state === "corrupt-meta");
    code = null;
    try { await s3.unlock(PASS); } catch (e) { code = e.code; }
    check("corrupt_meta_unlock_refused", code === "corrupt_meta", code);
    check("corrupt_meta_parts_untouched",
          fake.getItem("whole:Corrupt:Item") === itemRaw);
  }

  // 6. Python-seeded meta/envelopes unlock in JS; interrupted
  //    plaintext migration completes on unlock.
  {
    const fake = new FakeStorage();
    for (const [k, v] of Object.entries(seed.pythonSeed))
      fake.setItem(k, v);
    const s = make(loadSnippet(), fake, "PyShop");
    const result = await s.unlock(PASS);
    check("python_envelope_unlocks_in_js",
          s.load("Item", [])[0].name === "SecretAdaRecord");
    check("interrupted_migration_completes",
          result.migratedParts.includes("audit") &&
          !fake.allText().includes("plain audit secret"));
  }

  // 7. identity passphrase UI bind against a minimal fake DOM.
  {
    const elements = new Map();
    function el() {
      return { hidden: false, textContent: "", value: "", checked: false,
               style: {}, attrs: {}, handlers: {},
               setAttribute(k, v) { this.attrs[k] = v; },
               getAttribute(k) { return this.attrs[k]; },
               addEventListener(name, fn) { this.handlers[name] = fn; },
               querySelector() { return el(); },
               querySelectorAll() { return []; },
               focus() {} };
    }
    function q(sel) {
      if (!elements.has(sel)) elements.set(sel, el());
      return elements.get(sel);
    }
    const root = { querySelector: q,
      querySelectorAll: sel => sel.includes("password")
        ? [q("[data-wp-unlock-pass]")] : [] };
    const events = [];
    let unlockedWith = null;
    const sandbox = { console, TextEncoder, TextDecoder, setTimeout,
      clearTimeout,
      CustomEvent: class { constructor(name, opts) {
        this.type = name; this.detail = opts && opts.detail; } },
      document: { querySelector: () => root,
                  dispatchEvent: e => { events.push(e.type); } },
      WholeStorage: {
        strength: null,
        status: () => ({ state: unlockedWith ? "unlocked" : "locked" }),
        unlock: async pass => { unlockedWith = pass;
                                return { state: "unlocked" }; }
      } };
    sandbox.globalThis = sandbox; sandbox.window = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(identityJs, sandbox);
    check("ui_shows_unlock_panel_when_locked",
          q("[data-wp-unlock]").hidden === false &&
          q("[data-wp-set]").hidden === true &&
          q("[data-wp-unlocked]").hidden === true);
    check("ui_strength_mirror",
          sandbox.window.WholePassphraseUI.strength("password123")
            .label === "weak" &&
          sandbox.window.WholePassphraseUI.strength(PASS).score >= 3);
    q("[data-wp-unlock-pass]").value = PASS;
    q("[data-wp-unlock-form]").handlers.submit(
      { preventDefault() {} });
    await new Promise(r => setTimeout(r, 30));
    check("ui_unlock_calls_storage_and_emits",
          unlockedWith === PASS &&
          events.includes("whole:storage-unlocked"), events.join(","));
    check("ui_clears_password_and_shows_unlocked",
          q("[data-wp-unlock-pass]").value === "" &&
          q("[data-wp-unlocked]").hidden === false);
  }

  console.log(JSON.stringify(out));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(shutil.which("node"),
                     "node not available; JS string-contract and "
                     "Python envelope tests above still cover format")
class NodeStorageHarnessTest(unittest.TestCase):
    def test_storage_lifecycle_in_node_vm(self):
        # Python-seeded storage: meta + Item envelope from build_meta,
        # plus a plaintext audit part (interrupted migration).
        meta, envelopes = build_meta(
            PASS, {"Item": [{"_id": "1", "name": SECRET}]},
            iterations=FAST, product="PyShop")
        seed = {"pythonSeed": {
            "whole:PyShop:__crypto__": json.dumps(meta),
            "whole:PyShop:Item": json.dumps(envelopes["Item"]),
            "whole:PyShop:audit": json.dumps(
                [{"message": "plain audit secret"}]),
        }}
        frag = identity_fragment(
            product="Shop", operations=[{"name": "Pay"}],
            encrypt_storage=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "storage.js").write_text(STORAGE_JS,
                                            encoding="utf-8")
            (tmp / "identity.js").write_text(frag["js"],
                                             encoding="utf-8")
            (tmp / "seed.json").write_text(json.dumps(seed),
                                           encoding="utf-8")
            (tmp / "driver.js").write_text(DRIVER, encoding="utf-8")
            for name in ("storage.js", "identity.js", "driver.js"):
                check = subprocess.run(
                    ["node", "--check", str(tmp / name)],
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(check.returncode, 0,
                                 f"{name}: {check.stderr}")
            proc = subprocess.run(
                ["node", str(tmp / "driver.js"), str(tmp / "storage.js"),
                 str(tmp / "identity.js"), str(tmp / "seed.json")],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout.strip().splitlines()[-1])
        failed = {name: result["details"].get(name, "failed")
                  for name, ok in result["checks"].items() if not ok}
        self.assertEqual(failed, {},
                         f"checks run: {sorted(result['checks'])}")
        self.assertGreaterEqual(len(result["checks"]), 35)
        # JS-written envelope decrypts in Python (format compatible).
        envelope = result["exported"]["jsEnvelope"]
        self.assertTrue(is_envelope(envelope))
        self.assertEqual(decrypt_json(PASS, envelope),
                         [{"_id": "1", "name": SECRET}])


if __name__ == "__main__":
    unittest.main()
