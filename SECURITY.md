# Security Policy

## Reporting a vulnerability

Please do **not** open a public issue for a security vulnerability.

Report privately through GitHub private vulnerability reporting:
<https://github.com/hqmdtbmw/whole/security/advisories/new>

That form is the reporting route — there is no security email
address for this project, so please do not send vulnerability
details to any other address or post them publicly. If the form is
unavailable to you, open a public issue that says only that you
need the private reporting route enabled, with no vulnerability
details in it, and the maintainer (@hqmdtbmw) will follow up.

Include in your private report:

- what you found and where (file, command, or endpoint),
- a minimal reproduction (a `.whole` file, request, or script),
- the impact you believe it has, and
- whether you have disclosed it anywhere else.

Whole is maintainer-led and small, so response times are best
effort, not a contractual SLA: we aim to acknowledge a report
within 7 days and to agree a disclosure timeline with you, and we
will say so plainly if a fix will take longer. Please allow a
reasonable window for a fix before public disclosure; we will credit
reporters who want credit when the fix ships. Good-faith research
that avoids harming others' data or availability is welcome and will
not be treated as abuse.

## Supported versions

Whole is pre-1.0 (release candidate line). Until 1.0.0 ships, only
the latest release receives security fixes; older 0.x versions do
not get backports.

| Version | Supported |
|---|---|
| Latest 1.0.0-rc / 1.x release | ✅ |
| 0.9.x and earlier | ❌ (upgrade) |

This table must be updated at each release (see `GOVERNANCE.md`).

## Scope

In scope — the toolchain and what it generates:

- **Parser/checker:** crashes, hangs, or diagnostics that let an
  unsafe graph build (e.g. money movement without consent/mandate
  checks, permission bypass by actor confusion).
- **Runtime/server** (`whole serve`, hosted sync/registry): auth and
  token handling, actor/identity permission checks, tenant
  isolation, rate limiting, secure headers, path traversal, audit
  log integrity or redaction failures.
- **MCP server:** sandbox escape from `WHOLE_MCP_ROOT`, arbitrary
  file read/write via tool arguments.
- **Sync/registry:** forged or unsigned event/module acceptance,
  signature verification bypass, tampered-module install.
- **Generated apps:** XSS or CSP bypass in generated HTML/JS,
  invariant enforcement gaps (oversell, double-booking, uniqueness)
  that the checker promised to prevent, encrypted-storage envelope
  flaws.
- **Payments/consent logic:** mandate limit, expiry, revocation, or
  idempotency bypass. (The bundled provider is a local sandbox —
  no real money moves — but the mandate logic is the security
  boundary a real integration will rely on.)

Out of scope: vulnerabilities in your own `.whole` product logic,
in third-party hosting you deploy generated apps to, or in the
Python interpreter itself (report those upstream). Denial of service
against a server you run yourself with local-dev settings (below)
is a configuration issue, not a vulnerability — but a DoS that works
against default settings is in scope.

## Known caveats — read before deploying

These are documented limits, not undiscovered bugs. Reports that
restate them without a new bypass will be closed as known:

- **Pure-Python crypto is not constant-time.** The bundled AES-GCM,
  Ed25519, and WebAuthn verification (`whole/app_crypto.py`,
  `whole/node_identity.py`, `whole/webauthn.py`) are reference
  implementations proven against published test vectors, written to
  keep the zero-dependency guarantee. They are **not** hardened
  against timing or other side-channel attacks and have had no
  independent audit. For production secrets, prefer platform
  crypto (WebCrypto in generated apps, your platform keystore) and
  treat the Python implementations as correctness references.
- **No platform authenticator has been tested** for the WebAuthn
  verifier, and there is no attestation trust chain/MDS validation.
  The legacy test authenticator and body-token modes exist behind
  explicit flags (`--allow-test-authenticator`,
  `--allow-body-tokens`) and warn loudly; never enable them outside
  local development.
- **Runtime auth is local-dev grade by default.** Actor tokens can
  be minted by anyone who can reach `POST /api/tokens`; keep the
  server on localhost, disable the token endpoint, or use identity
  mode (`--require-identity`) before exposing it to any untrusted
  network.
- **Sync signing and hosted bearer auth are opt-in** via environment
  keys (`WHOLE_SYNC_KEY`, `WHOLE_HOSTED_TOKEN`, 0600 key files).
  Without them, peers are trusted. Never commit keys;
  `whole scan-secrets .` must report zero findings before any push.
- **Payments are sandbox/mandate logic only.** The Paystack and
  Flutterwave adapters are unconfigured skeletons: no keys, no
  network calls, they refuse until a reviewed integration lands.
  Do not wire real money through unreviewed code.
- **Registry signing is HMAC with a shared key**, not public-key
  identity, and there is no public registry service. Treat module
  provenance accordingly.
- **Tenant header is an isolation context, not authentication.**
  `X-Whole-Tenant` must be paired with person/actor auth; a
  deployment that trusts the header alone is misconfigured.

## Hardening checklist for deployers

1. Serve generated apps over HTTPS; keep the strict CSP and SRI
   asset mode (avoid `--single-file` in production).
2. Run the runtime with identity mode, token endpoint disabled or
   localhost-only, and header-only tokens.
3. Set sync/hosted keys via environment or 0600 files; rotate on
   suspicion.
4. Keep passphrase/recovery-key UX honest: encrypted-storage
   passphrase loss without a recovery key is permanent data loss.
5. Track releases and upgrade promptly; pre-1.0 fixes land only on
   the latest release.
