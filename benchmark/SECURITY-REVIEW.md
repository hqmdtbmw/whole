# Whole security review — v0.7 Lane 6 (hardening + SBOM + reproducible builds)

Scope reviewed end to end: `whole/runtime.py`, `whole/hosted.py`,
`whole/mcp_server.py`, `whole/playground.py`, `whole/generator.py`,
`whole/security.py`, `whole/registry.py`, `tests/test_security.py`,
plus grep sweeps of the rest of `whole/` for SQL construction, shell
execution, outbound HTTP, token handling and header emission.
Local only; nothing published, pushed, spent or contacted. No real
credentials appear in code, tests or this document.

Severity is judged for the intended deployment (local/LAN, one
operator, agent-driven authoring), not for a public multi-tenant
service — several "medium" findings would be "high" if any server here
were exposed to an untrusted network without the documented gates.

## Findings

| # | Severity | Location | Finding | Status |
|---|----------|----------|---------|--------|
| H1 | High | `whole/mcp_server.py` `_load_source` (pre-fix) | `path` arguments to read/check/diagnostics/simulate/build were opened unsandboxed: an agent tool was an arbitrary-file-read oracle (`/etc/passwd`, `~/.ssh/...`, any `.whole` outside the workspace). Only `apply_patch` was sandboxed. | **Fixed** — all paths resolve through `_sandboxed_path` (WHOLE_MCP_ROOT/cwd, plus system temp for reads), must end `.whole`, 1MB cap. Attack tests: `McpAttackTest.test_arbitrary_file_read_refused`, `test_non_whole_file_inside_root_refused`. |
| H2 | High | `whole/mcp_server.py` `_tool_build` (pre-fix) | `out` was any directory: build overwrote `index.html`/`manifests.json`/`graph.json` anywhere writable, following symlinks. | **Fixed** — `out` sandboxed (root or temp), sandbox root itself refused, symlinked target files refused, `newline=""` writes. Tests: `test_build_outside_sandbox_refused_and_writes_nothing`, `test_build_refuses_symlink_target`. |
| H3 | High | `whole/hosted.py` `registry_install_http` (pre-fix) | Module `name` flowed into `os.path.join(dest_dir, name)`: `../../evil` escaped the install dir (manifest name check did not help — attacker controls the payload). Payload files had no count/size cap, base64 was not validated, `manifest.json` could be smuggled in `files`. | **Fixed** — name allowlist `^[a-z][a-z0-9-]*$` before any request, `safe_join` dest, symlink dest refused, ≤64 files / ≤32MB decoded, `b64decode(validate=True)`, `manifest.json` in files refused. Test: `HostedAttackTest.test_install_traversal_and_payload_attacks`. |
| H4 | Medium | `whole/hosted.py`, `whole/playground.py` body parsing (pre-fix) | `int(Content-Length)` unguarded: non-numeric crashed the handler; **negative** length made `rfile.read(-1)` block until EOF (trivial DoS); `Transfer-Encoding: chunked` was ignored, desynchronising HTTP/1.1 keep-alive framing (smuggling shape); oversized bodies were rejected without closing, leaving body bytes to be parsed as the next request. | **Fixed** — shared `security.parse_content_length` (digits only, no duplicates, no TE, cap) + `close_connection = True` on any framing error/auth failure/unknown POST route. Tests: `test_content_length_attacks`, raw-socket negative-length tests for both servers. Coordinator applied the same fix to runtime/interop — see D1. |
| H5 | Medium | `whole/hosted.py`, `whole/playground.py` (pre-fix) | No rate limiting (runtime had it, these did not): unauthenticated flood / CPU burn via playground check-simulate-build on 200KB sources. No socket timeout (slow-loris). | **Fixed** — per-IP fixed window (hosted 600/min incl. `/health`, playground 240/min, both configurable, `None` disables for trusted tests), handler `timeout = 30`. Tests: rate-limit tests for both. |
| H6 | Medium | `whole/hosted.py`, `whole/playground.py` (pre-fix) | No Origin/Host guard: a website could POST cross-origin to a loopback server (CSRF shape; JSON content-type preflight limited reads, not execution), and DNS rebinding could reach a server that believed itself local-only — worst for hosted with no `auth_token` (sync import) and playground build. | **Fixed** — `security.request_origin_allowed`: cross-origin `Origin` refused; loopback bind requires loopback `Host`. Tests: `test_origin_and_host_guard` + per-server 403 tests. Runtime equivalent fixed by coordinator — see D2. |
| H7 | Medium | `whole/hosted.py` client `_request` (pre-fix) | SSRF-shaped inputs: `base_url` accepted any scheme (`file://`, `ftp://` via urlopen), embedded credentials (leaked into error messages with the full URL), redirects were followed **with the Authorization header**, responses were read unbounded, and a CRLF-bearing `auth_token` went straight into a header. | **Fixed** — http(s) + host required, no userinfo/fragment, redirects refused (`_NoRedirect`), 64MB response cap, header validation, errors name the host only. Private/LAN addresses deliberately still allowed (LAN hosting is the product); do not pass untrusted `base_url` values. Tests: `test_client_ssrf_shapes_refused`, `test_client_refuses_redirect_with_token`. |
| H8 | Medium | `whole/mcp_server.py` (pre-fix) | Unbounded inputs: inline source, on-disk file and one stdio line had no size cap (memory/CPU DoS); `format_value` rendered `nan`/`inf` bare and stringified dicts; `apply_patch` truncated in place (crash = corrupted file) and accepted non-`.whole` targets. | **Fixed** — 1MB source/file cap, 2MB stdio line cap with drain-and-refuse, non-finite/dict values rejected, atomic same-directory replace preserving mode, `.whole` only. Tests: `test_oversized_source_and_stdio_line_refused`, `test_patch_rejects_non_finite_and_dict_values`, `test_apply_patch_non_whole_refused`. Patch-value block injection was already safe (JSON quoting) and is now regression-tested: `test_patch_value_cannot_inject_blocks`. |
| H9 | Medium | `whole/security.py` `RateLimiter`/`TokenStore` (pre-fix) | Unbounded state: rate-limiter buckets grew per attacker-minted key forever; token store had no cap. | **Fixed** — `max_keys=10000` with expired-bucket pruning and fail-closed for new keys when full; `max_tokens=100000` with expired pruning then `RuntimeError`; actor/scope type validation. Tests: `test_rate_limiter_memory_bounded_and_fails_closed`, `test_token_store_bounded_and_validated`. |
| H10 | Low | `whole/security.py` `safe_join` (pre-fix) | Windows-shaped escapes (`..\secret`, `C:/...`, UNC) passed on POSIX and would explode if the tree were ever used on Windows; NUL/bytes parts raised non-ValueError shapes. | **Fixed** — refused on every platform. Test: `test_safe_join_windows_and_nul_escapes`. Residual: check-then-open TOCTOU if an attacker can swap a symlink between resolve and open; accepted for local single-operator use, documented in code review notes below. |
| H11 | Low | `whole/security.py` key loading (pre-fix) | `load_key`/`generate_key` accepted 1-byte signing keys. | **Fixed** — 16-byte floor (`MIN_KEY_BYTES`); `generate_key()` still mints 32. `sign_*` intentionally not floored so `verify_*` with a wrong short key returns `False` instead of raising. Test: `test_weak_keys_refused`. |
| H12 | Low | `whole/hosted.py` (pre-fix) | Empty-string `auth_token` silently meant "no auth" (falsy check); registry 404s leaked the server-side registry path via `str(e)`; unknown-route errors reflected the request path; sync import errors echoed internals; CSP header missing (subset header set). | **Fixed** — empty/non-string token raises at construction; generic error messages; full `SECURE_HEADERS` incl. CSP. Test: `test_empty_auth_token_is_not_no_auth`. `/health` still reports `node_id`/`state_hash` unauthenticated (liveness + convergence probe); accepted, noted here. |
| H13 | Low | `whole/playground.py` (pre-fix) | Page sent only nosniff/cache headers — no CSP, no frame protection — while rendering a preview of caller-generated HTML. | **Fixed** — `PAGE_HEADERS`: `default-src 'none'`, inline script/style only, `connect-src 'self'`, `frame-ancestors 'none'`, `X-Frame-Options: DENY`, etc. Preview iframe already had `sandbox="allow-scripts"` (opaque origin). Test: `test_security_headers_and_rate_limit`. |
| H14 | Low | `whole/security.py` `apply_secure_headers` (pre-fix) | Caller-supplied header names/values were sent unvalidated (CRLF injection shape if a value ever became user-controlled). | **Fixed** — `validate_header` on every pair. Test: `test_header_injection_rejected`. |
| H15 | Info | `whole/generator.py`, `whole/playground.py` build | XSS review of generated apps: graph text is `html.escape`d, embedded config JSON neutralises `<`/U+2028/U+2029, record rendering uses `textContent`/`createElement` (no `innerHTML` anywhere in generator/components), design colour/font tokens are allowlist-regex sanitised with safe fallbacks. | **No flaw found; regression-tested** — `test_generated_preview_escapes_xss_and_css_injection` drives `</script><script>…`, `onerror=…`, and CSS-breakout colour/font payloads through playground build; none survive unescaped. |
| H16 | Info | `whole/runtime.py`, `whole/identity.py`, `whole/registry.py` | SQL injection review: every query is parameterised (`?` placeholders); the single f-string query (`identity.py` `DELETE FROM {table}`) iterates a literal tuple of table names. Command injection: no `shell=True`/`os.system` anywhere; subprocess call sites (browser_verify/native_assets/visual) use argv lists. Template injection: generator uses fixed templates + escaped substitution, no eval/format on graph text. | **No flaw found.** |
| H17 | Info | Token handling (`security.py`, `runtime.py`, `hosted.py`) | Actor/person tokens stored only as SHA-256 hashes, shown once; hosted bearer and identity-admin comparisons are constant-time (`hmac.compare_digest` / `secrets.compare_digest`); hosted client no longer leaks credentials in errors (H7); servers suppress request logging (`log_message` no-op) so Authorization headers are not logged. | **Sound;** body-carried tokens in runtime are D3. |

## Documented findings in non-owned files (coordinator to apply)

These were **not** edited (ownership). Exact proposed patches:

### D1 — Medium — `whole/runtime.py:1868` and `whole/interop.py` body parsing

Same H4 bug: `length = int(self.headers.get("Content-Length") or 0)`,
negative length blocks on `rfile.read(-1)`, chunked TE desyncs
keep-alive. Patch `_read_json_body` to:

```python
from .security import parse_content_length  # already imports from .security
try:
    length = parse_content_length(self.headers, _MAX_BODY)
except ValueError as e:
    self.close_connection = True
    status = 413 if str(e).startswith("too large") else 400
    return None, (status, "invalid_request", "invalid or oversized body")
```

(and the identical shape in `whole/interop.py`'s handler).

### D2 — Medium (High if exposed) — `whole/runtime.py` HTTP has no Origin/Host guard; permissive defaults

`make_server`/`serve` default `require_auth=False`,
`allow_token_endpoint=True` (`runtime.py:1809`, `:2556`): anyone who
can reach the socket — including a rebound public hostname or a
cross-origin form POST — can mint an actor token at `POST /api/tokens`
and execute operations. The runtime has rate limiting but no
`request_origin_allowed` check. Proposed: call
`request_origin_allowed(self.headers, host)` at the top of
`do_GET`/`do_POST` (403 + close on refusal, as hosted/playground now
do), and refuse `allow_token_endpoint=True` combined with a
non-loopback `host` unless `require_auth`/`require_identity` is on.
CLI `serve` wiring is the coordinator's call; defaults are documented
as local-dev, so this is hardening, not a behaviour break for loopback
same-origin use.

### D3 — Low — `whole/runtime.py` tokens accepted in request body

`_person_token`/`_actor_token` accept `person_token`/`token` in the
JSON body. Bodies are more likely than headers to be logged by
proxies/debuggers. Reserved keys are already stripped from audit
inputs (`runtime.py:1484`), so this is exposure hygiene only:
deprecate body tokens, keep header forms.

### D4 — Low — `whole/runtime.py:1462` audit log persists inputs verbatim

`inputs_json` stores caller inputs as-is; an operation input field
named e.g. `password`/`api_key` would be persisted and returned by
`GET /api/audit`. Proposed: redact values whose key matches
`(?i)password|secret|token|api[_-]?key` before insert (keep the key,
replace the value with `"[redacted]"`).

### D5 — Low — generated app storage (`whole/generator.py`)

Records, offline queue and audit log persist in `localStorage`
plaintext, and the generated page needs CSP `script-src
'unsafe-inline'` (inline script/style by design; see
`security.APP_HEADERS`). Any future XSS in a generated app therefore
has full record access, and records survive on shared devices.
Accepted local-first trade-off for now; the durable fix is external
JS/CSS assets (strict CSP) plus a documented "clear site data" story.
Record ids use `Date.now()` + `Math.random()` — fine as local ids,
not unguessable tokens; never use them as capability references.

### D6 — Info — `whole/cli.py` build/native/eject output paths

Operator-invoked CLI writing to an operator-chosen `--out` is not a
vulnerability; noted only because MCP build (H2) needed the sandbox
the CLI deliberately does not have. No change proposed.

## SBOM (`whole/hardening.py:303`)

`generate_sbom(build_dir, product_name=None, registry_dir=None,
registry_modules=(), source_date_epoch=None)` returns an
SPDX-2.3-JSON-shaped document; `write_sbom(...)` writes it
deterministically (sorted keys, trailing newline) and returns
`{written, packages, files, sha256}`.

- Packages: the product, the `whole-lang` toolchain (version from
  `whole.__version__`), and each named registry module.
- Files: every product build file and every `whole/*.py`, SHA-256,
  relative `./` names only — no absolute paths.
- Zero external dependencies stated explicitly in the document
  comment and per-package comments (pyproject `dependencies = []`,
  stdlib only); no external package entries exist to list.
- Registry modules carry manifest provenance (`content_hash`,
  algorithm, signed yes/no — never the signature value), licence,
  author, version, and file hashes recomputed from disk rather than
  trusted from the manifest.
- Deterministic: sorted walks, hash-derived SPDX ids, `created` from
  `SOURCE_DATE_EPOCH` or the fixed epoch — two runs are byte-identical
  (tested).

CLI hook for the coordinator (not wired, `cli.py` not owned):

```text
whole sbom <build_dir> [--out sbom.spdx.json] [--registry registry]
           [--module booking ...]     -> hardening.write_sbom(...)
whole verify-reproducible <file.whole> [--hash-seeds 0,1]
                                      -> hardening.verify_reproducible(...)
whole scan-secrets [root]             -> hardening.scan_for_secrets(...)
```

Until wired: `python3 -m whole.hardening sbom|verify|scan ...`.

## Reproducible builds (`whole/hardening.py:137`)

`verify_reproducible(source, hash_seeds=None)` builds twice into fresh
temp dirs (exactly the CLI build bytes: `index.html`,
`manifests.json`, `graph.json`) and compares hash trees file by file;
with `hash_seeds=(0, 1)` each build runs in a subprocess under that
`PYTHONHASHSEED`, proving no hash-order nondeterminism. A
checker-refused source passes only if both builds refuse identically
and write nothing. `verify_examples(dir)` covers a whole directory;
`hash_tree`/`tree_hash` are the primitives.

Results, 2026-12-31, this machine (Python 3.12):

| Example | Result | Tree hash (sha256, first 16) | Files |
|---------|--------|------------------------------|-------|
| barbershop.whole | built, byte-identical (also across PYTHONHASHSEED 0/1) | `31cb8f00f3701d2b` | graph 5,877 B; index 77,316 B; manifests 5,201 B |
| clinic.whole | built, byte-identical | `8ff4a26fa6733092` | graph 8,419 B; index 90,164 B; manifests 7,621 B |
| inventory.whole | built, byte-identical | `9a1c85d3949e0a91` | graph 8,559 B; index 73,521 B; manifests 7,537 B |
| logistics.whole | built, byte-identical | `d06d74db5ad8e85c` | graph 21,066 B; index 116,814 B; manifests 25,974 B |
| lvnchess.whole | built, byte-identical | `3d21907918e148da` | graph 49,262 B; index 217,098 B; manifests 61,169 B |
| school-fees.whole | built, byte-identical | `21d3abbcc2d46c9e` | graph 20,814 B; index 113,246 B; manifests 19,363 B |
| broken.whole | refused identically both builds (8 checker errors, nothing written) | empty tree | — |

No nondeterminism source was found in the generator path: no
wall-clock, random, uuid or environment input reaches build output
(the `Date.now`/`Math.random` in generated JS are runtime record ids,
not build bytes); dict insertion order is source order; set iteration
does not leak (proven across hash seeds for barbershop, and manually
for all examples at seeds 0/1/42 during the review). File mtimes are
excluded from tree hashes by design — byte identity is the claim, not
archive identity. Native/eject/benchmark outputs were out of scope for
the verifier; benchmark reports intentionally embed `generated_at`
timestamps and are not reproducible artefacts.

## Secrets-hygiene scan (`whole/hardening.py:497`)

`scan_for_secrets(root)` — regex patterns for private-key headers,
AWS/GitHub/Slack/Stripe/JWT/bearer shapes and credential assignments;
returns locations only (`path`, `line`, `kind`), never matched values.

Repo scan, 2026-12-31: **340 files scanned, 0 findings.**
With `include_placeholders=True`: 10 credential-assignment hits, all
inside `tests/` fixtures (`tests/test_hosted.py` ×9,
`tests/test_identity.py` ×1) — short dummy bearer/admin values in
tests, classified as placeholders. No real credential-shaped string
was found anywhere in the repo. Limits: regex shapes only (a secret
with no known prefix and no assignment context will not match),
binary/oversized (>2MB) files skipped, `tests/` credential
assignments are placeholder-classified so a real secret planted there
would need `include_placeholders=True` review.

## Tests

`tests/test_v07_hardening.py` — 32 attack/regression tests, all
passing, covering every **Fixed** finding above plus SBOM
determinism/provenance, per-example reproducibility (incl. cross-seed
subprocess builds), and the secrets scan (planted assembled fake +
clean repo gate). Existing suites for the touched modules
(`test_security`, `test_hosted`, `test_playground`, `test_mcp`) still
pass unchanged.

## Honest limits

- Rate limiting is per-IP fixed-window in one process: behind a proxy
  all clients share a bucket; it is a flood brake, not quota/auth.
- Sandbox checks resolve symlinks before opening; a local attacker
  who can already write inside the root can race a symlink swap
  (TOCTOU). Closing that needs `openat2`-style flags Python stdlib
  does not expose portably.
- Hosted client still trusts the operator-chosen peer: a malicious
  peer can return a well-formed but hostile module — the registry
  verification gate (hashes + checker + simulator) is the defence,
  and it runs before install. Unsigned modules remain installable
  when no signing key is configured (existing v0.4 contract).
- SBOM is SPDX-shaped, not validated against the official SPDX JSON
  schema by a validator (zero-dependency constraint); field names and
  relationship types follow SPDX 2.3.
- Reproducibility is proven for the web build (`index.html` +
  manifests + graph) on one platform/Python; cross-OS byte identity
  is designed for (`newline=""`, sorted walks) but only Linux-tested.

## Coordinator integration status (v0.7)

D1 (runtime/interop Content-Length), D2 (runtime Origin/Host guard)
and D4 (audit input redaction) were applied by the coordinator during
integration. D3 (body tokens) remains accepted hygiene debt for
local-dev compatibility; D5/D6 unchanged as documented.
