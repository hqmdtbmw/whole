# Security model: what Whole protects, and what it does not

This document is the honest boundary. It states the assets, the
trust boundaries, the controls that actually exist in the code, and
the limits that are known and documented rather than undiscovered.
If you are deploying something generated or served by Whole, read
the *Known limits* and *Deployer checklist* sections before you
expose it to anyone. Vulnerability reporting lives in
[SECURITY.md](../SECURITY.md); the architecture this model sits on
is [ARCHITECTURE.md](ARCHITECTURE.md).

Whole's security posture in one paragraph: the compiler refuses
under-scoped products (money without consent, operations without
actors, journeys without failure branches), the runtime executes
every surface through one permission/validation/consent/audit path,
and generated apps ship with a strict CSP and no external assets.
Against that, the bundled payments and notification transports are
sandboxes, the pure-Python crypto is not constant-time, native
output is stubs, and the default runtime auth is local-dev grade.
Both halves are true at once; neither cancels the other.

## Assets

- **Product scope itself.** The graph is the contract: actors,
  privacy, invariants, consent limits, unknowns. A toolchain that
  silently invents scope (a payment provider, a permission, a
  default design) is a security failure before any code runs.
- **Records and their privacy.** Entity data, field-level privacy
  (`private`, `owner_only`, `shared`), owner scoping, tenant
  isolation, and the append-only audit/event log that proves what
  happened.
- **Authority to act.** Actor roles, per-person capability grants
  and delegations, consent mandates for money, registry module
  provenance, sync peer identity.
- **Keys and tokens.** Runtime/identity tokens, sync signing keys,
  hosted bearer tokens, registry signing keys, node identity keys,
  encrypted-storage passphrases and recovery keys.
- **Generated output integrity.** What `whole build`/`native`/
  `systems-eject` emits is what users run; golden-pinned,
  reproducible output is how a reviewer knows it did not change
  under them.

## Trust boundaries

1. **Author to compiler.** `.whole` source is untrusted input to the
   parser/checker (an agent may have written it). It must not crash
   or hang the toolchain, escape the MCP patch sandbox, or smuggle
   a graph past the checker that moves money without consent or
   permissions an undeclared actor. Source files are size-capped
   (4 MiB in the CLI loader).
2. **Caller to runtime.** Browsers, API clients and agents are
   untrusted callers of `WholeRuntime.execute`. Permission,
   validation, consent, idempotency, rate limiting and audit are
   enforced server-side, identically for every surface. The actor
   selector in a generated web app is a role switch for local use,
   not enforcement.
3. **Tenant to tenant, product to product.** Tenants inside one
   deployment and federated products calling each other are
   mutually untrusted. Isolation fails closed; federation crosses
   only through declared contracts.
4. **Peer to peer.** Sync and identity-sync peers may be offline,
   stale or hostile. Events are idempotent, conflicts resolve
   deterministically and auditably, revocation wins over stale
   grants, and signing (when configured) is verified before
   acceptance.
5. **Module to product.** Registry fragments are third-party scope
   entering your graph. They are provenance-hashed, gated on
   checker + simulator evidence, and expansion refuses collisions
   and tampered modules.
6. **Generated app to browser.** Generated HTML/JS runs in a
   hostile page environment: strict CSP, SRI-hashed external
   assets, escaped rendering, and optional encrypted local storage
   are the controls; anything stored in plaintext `localStorage`
   without `encrypt_storage` is readable by anyone with the device
   or an XSS foothold.

## Controls that exist

### Compiler and authoring

- Structured refusal: money operations require `policy Money`
  (`W006`) and warn without a consent node (`W009`); operations
  require a declared actor (`W003`); references must resolve
  (`W008`, `W012`, `W014`); design contrast is computed, not
  eyeballed (`W013`); component byte budgets are enforced
  (`W030`); algorithm output that breaks its contract is refused
  (`W029`).
- MCP `whole_apply_patch` is sandboxed to `WHOLE_MCP_ROOT`
  (default: current directory); escaping paths are refused with the
  file unchanged. `whole_propose_patch` writes nothing.
- Importers (OpenAPI, SQL, GraphQL, Protobuf, JSON Schema, CSV)
  declare `unknown`s for scope the source cannot express; they do
  not invent actors, privacy or design.
- `whole scan-secrets .` must report zero findings before any push;
  release gates include it ([GOVERNANCE.md](../GOVERNANCE.md)).

### Runtime and identity

- One execution path (`WholeRuntime.execute`): actor permission
  (including `extends` inheritance), typed validation, invariant
  enforcement with atomic effects, consent/mandate checks,
  idempotency keys, append-only audit. A refused operation changes
  nothing and says why, with the declared failure branch.
- Tokens expire and can be revoked; only SHA-256 hashes are stored,
  plaintext is shown once at issue; signature/token comparisons use
  `hmac.compare_digest`. Tokens are header-only by default; body
  tokens need the explicit legacy `--allow-body-tokens` flag.
  `/health` detail requires auth. HTTP servers rate-limit and send
  secure headers.
- Identity mode (`whole serve --require-identity`): per-person
  role assignments and capability grants scoped by
  operation/entity/amount/expiry; delegation never exceeds the
  delegator's scope; revocation cascades; records are owner-scoped
  by default with per-record sharing; field privacy is enforced in
  reads and search (private values never match search).
- Tenancy fails closed: untagged records belong to no tenant and
  are refused/filtered, cross-tenant access is 404-shaped.
  Federation refuses unknown/mistyped inputs and undeclared
  outputs, requires consent on both sides, dual-audits, and never
  leaks callee internals in errors.
- WebAuthn verification (`whole/webauthn.py`) is real asymmetric
  verification shape: strict CBOR (duplicate keys and trailing
  bytes rejected, depth/size limits), COSE keys for
  ES256/EdDSA/RS256 with private parameters refused, attestation
  `none` and packed self. Per-node Ed25519 identity
  (`whole/node_identity.py`) gives pinned keys and rotation
  statements so sync/registry trust need not be symmetric.

### Money, consent, notifications

- Money moves only through a mandate: granting actor, allowed
  charge/refund/payout operations, per-transaction and total limits
  in minor units, currency, expiry, revocation, idempotency key,
  audit (`whole/payments.py`). Refunds belong in the `policy
  Money` rule and go to the original method in the examples'
  shape; the mandate logic is the boundary a real integration will
  rely on.
- Notifications re-check recipient consent at delivery,
  default-deny, and are audited (`whole/notifications.py`).

### Sync, registry, supply chain

- Sync events can be HMAC-signed (`WHOLE_SYNC_KEY` env or a 0600
  key file); identity sync uses signed envelopes with
  revocation-monotonic merge; sessions and credentials never sync.
- Registry modules carry provenance hashes and SBOM-style
  manifests, can be signed at publish and verified at install, and
  are gated on 0 checker errors plus a full simulator pass.
- Generated builds are deterministic and golden-pinned;
  `whole verify-reproducible` proves same-graph byte-identical
  output; `whole sbom` emits a dependency-free SBOM (there are no
  dependencies to list, which is the point); release bundles carry
  SHA256SUMS and are verified with `whole release-verify`.

### Generated apps

- External `app.css`/`app.js` with SRI hashes and a strict CSP (no
  `unsafe-inline`) by default; `--single-file` is the legacy inline
  mode. Dark tokens are contrast-verified; reduced-motion, print
  and RTL styles ship with the skins.
- `encrypt_storage: true` embeds the WebCrypto envelope
  (PBKDF2-HMAC-SHA256 + AES-256-GCM) with passphrase
  set/unlock/change/lock/recovery UX; records render only after
  unlock and plaintext DOM clears on lock.

## Known limits (read before deploying)

These are documented limits, not undiscovered bugs. Reports that
restate them without a new bypass will be closed as known
([SECURITY.md](../SECURITY.md)).

- **Payments are sandbox only.** `SandboxProvider` is a local
  deterministic ledger. The Paystack and Flutterwave adapters are
  unconfigured skeletons: no keys, no network calls, they refuse
  until a reviewed integration lands. No provider has been chosen;
  the safe default is cash-only/sandbox. Do not wire real money
  through unreviewed code, and declare the provider choice as an
  `unknown` with a safe default.
- **Notification transport is a sandbox ledger.** Consent,
  template and audit logic is real; no email/SMS/push provider is
  configured and no message leaves the machine.
- **Pure-Python crypto is not constant-time.** The bundled AES-GCM,
  Ed25519 and WebAuthn verification (`whole/app_crypto.py`,
  `whole/node_identity.py`, `whole/webauthn.py`) are reference
  implementations proven against published test vectors, written
  to keep the zero-dependency guarantee. They are not hardened
  against timing or other side-channel attacks and have had no
  independent audit. For production secrets prefer platform crypto
  (WebCrypto in generated apps, your platform keystore) and treat
  the Python implementations as correctness references.
- **No platform authenticator has been tested** for the WebAuthn
  verifier, and there is no attestation trust chain or MDS
  validation. The legacy test authenticator
  (`--allow-test-authenticator`) and body-token mode
  (`--allow-body-tokens`) exist behind explicit flags and warn
  loudly; never enable them outside local development.
- **Runtime auth is local-dev grade by default.** In actor-token
  mode, tokens can be minted by anyone who can reach
  `POST /api/tokens`. Keep the server on localhost, disable the
  token endpoint, or use identity mode before exposing it to any
  untrusted network. Generated-app actor selection is not auth.
- **Signing is opt-in and partly symmetric.** Sync signing and the
  hosted bearer token come from environment keys
  (`WHOLE_SYNC_KEY`, `WHOLE_HOSTED_TOKEN`, 0600 key files); without
  them, peers are trusted. Registry signing is HMAC with a shared
  key, not public-key identity, and there is no public registry
  service. Node Ed25519 identity exists, but pinned-key trust is
  yours to distribute; there is no PKI.
- **The tenant header is not authentication.** `X-Whole-Tenant` is
  an isolation context and must be paired with person/actor auth; a
  deployment that trusts the header alone is misconfigured.
- **Native output is stubs.** Whole Native emits a real installable
  PWA plus Swift/Kotlin stubs, scaffolds and checklists. No native
  binary is compiled, signed or submitted; store review, signing
  identities and platform entitlements are outside this code.
- **Systems output is skeletons.** Capability/bounds validation is
  real (`SYS0xx`); ejected C/Rust/WAT/FFI is skeleton code that has
  not been booted or hardware-tested. It is not a kernel and must
  not be presented as one.
- **Prose rules are not enforced.** Privacy sentences, price-lock
  prose and derived-state descriptions are declared scope. Only
  the documented invariant phrasings, typed fields, effect clauses,
  consent limits and actor/identity rules compile to enforcement.
  If your product's safety depends on a sentence, check the
  reference list before believing it.
- **Encrypted-storage passphrase loss is permanent** without a
  recovery key. Say so to users in the UX copy, not in a footnote.
- **Availability is single-process.** One stdlib HTTP server over
  one SQLite file, with rate limiting and structured refusal on
  corrupt/locked databases (`whole/resilience.py`). It is not a
  clustered or hardened internet-facing deployment; put a real
  reverse proxy, TLS and backups in front of anything public.
- **No independent security audit has happened.** The controls
  above are tested by the repository's test suite and the internal
  review in `benchmark/SECURITY-REVIEW.md`, not by an external
  auditor. The small-model authoring claim is likewise unproven;
  a checked graph is evidence about scope, not about the author.

## Deployer checklist

1. Serve generated apps over HTTPS; keep the strict CSP/SRI asset
   mode and avoid `--single-file` in production.
2. Run the runtime in identity mode (`--require-identity`), with
   the token endpoint disabled or localhost-only and header-only
   tokens. Never enable `--allow-body-tokens` or
   `--allow-test-authenticator` outside local development.
3. Pair `X-Whole-Tenant` with person/actor auth; use
   `--require-tenant` where a tenant context is mandatory.
4. Set sync/hosted/registry keys via environment or 0600 files,
   never commit them, rotate on suspicion, and run
   `whole scan-secrets .` before pushing.
5. Keep money in sandbox/cash-only until a provider is chosen and
   its integration is reviewed; keep mandate limits tight,
   expiring and revocable.
6. Decide `encrypt_storage` per product, and make passphrase/
   recovery-key UX honest about permanent loss.
7. Track releases and upgrade promptly; until 1.0.0 ships, only
   the latest release receives security fixes.
8. Before publishing this repository or any deployment, replace
   the placeholder security contact in [SECURITY.md](../SECURITY.md)
   with a real, monitored reporting route. A security policy
   nobody can reach is worse than none.

## What a security bug looks like here

In scope: parser/checker crashes, hangs or diagnostics that let an
unsafe graph build; auth, permission, tenant-isolation, rate-limit
or audit failures in the runtime/hosted servers; MCP sandbox
escape; forged sync/registry acceptance; XSS or CSP bypass in
generated apps; invariant gaps the checker promised to prevent;
mandate limit/expiry/revocation/idempotency bypass. Out of scope:
your own `.whole` product logic, third-party hosting you deploy
to, and the Python interpreter itself. Denial of service against
default settings is in scope; against a server you configured for
local development, it is a configuration issue. Report privately
through the route in [SECURITY.md](../SECURITY.md), with a minimal
reproduction; do not open a public issue first.
