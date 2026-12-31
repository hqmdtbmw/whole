# Whole registry threat model (rc3)

Status: **no public Whole registry exists yet.** What exists is a
local-directory registry (`whole/registry.py`, 8 shipped verified
modules under `registry/`) and a local/LAN hosted sync+registry HTTP
server (`whole/hosted.py`). This document models the threats a
*public* registry would face, states which mitigations are already in
code, and names the gaps plainly so nobody mistakes local readiness
for public readiness. Companion: `docs/SECURITY-MODEL.md`.

## Assets and trust boundaries

- **Module contents**: `fragment.whole` (a declarative graph fragment,
  not executable code), `manifest.json` (name, version, author,
  license, dependencies, contracts, SBOM `files[]` hashes,
  checker/simulator evidence, provenance `content_hash`, optional
  HMAC `signature`).
- **Consumer products**: a fragment expands into a product graph and
  then into a generated app/API/MCP surface. A malicious fragment is
  therefore *behaviour*, even though it is not arbitrary code: it can
  declare money operations, consent nodes, entities with privacy
  prose, integrations and workflows that the host product then ships.
- **Keys/tokens**: hosted bearer token, sync signing key, registry
  HMAC signing key. All are shared secrets today; none is a
  per-maintainer identity.
- **Boundaries**: publisher → hosted registry (HTTP, bearer auth);
  hosted registry → consumer install (HTTP download, then local
  verification gate before anything lands on disk); local registry
  directory → `expand_use` (verification gate before splicing).
  The registry server itself is *not* trusted by the consumer for
  integrity: hashes/provenance/signature/gate are re-checked
  client-side. It *is* trusted for availability and for not serving
  a rollback to a consumer who has no floor/pin (see Replay).

## What verification actually proves

A module is listed, installed, published or expanded only if:

1. every `files[]` sha256/byte count and the provenance
   `content_hash` (fragment bytes + canonical manifest) recompute
   exactly — post-publish tampering fails (`R004`);
2. `contracts.provides` exactly matches the fragment's nodes and
   `contracts.requires` is honestly declared (`R005`);
3. wrapping the fragment plus dependencies in a synthetic host
   product checks with 0 checker errors and passes every simulator
   scenario (`R006`) — evidence is re-run at verify time, not merely
   trusted from the manifest;
4. when a signing key is supplied, the manifest HMAC verifies;
   a tampered signed module is rejected even if hashes were
   recomputed by the tamperer.

It does **not** prove the module is safe, honest, well-maintained or
authored by who `author` claims. The gate proves shape and declared
behaviour, not intent.

## Threats

### 1. Malicious module

*Attack*: publish a fragment that passes the checker/simulator but
harms the host product — e.g. a money operation with a weak consent
rule, an entity whose privacy prose over-shares, an integration
pointing at an attacker provider, invariants that look strong and
enforce little. The checker enforces declared rules; it cannot tell
a bad rule from a good one.

*Present*: no arbitrary code execution at expand/install time
(fragments are graph data; `use` expansion is textual splicing with
collision `R002` and unsatisfied-requirement `R003` refusals, never
silent override); contract honesty gate; simulator gate; SBOM hashes
+ provenance (`sbom_report`); optional HMAC signature; consumer-side
re-verification of every download before it touches the destination
registry; name collisions with host nodes refuse rather than shadow.

*Gaps*: no human review, no reputation/download signals, no static
"dangerous capability" lint (money/consent/integration declarations
are not flagged for extra scrutiny at publish), no sandbox diff of
what a version changed behaviourally, `author`/`license` are
self-asserted strings. **A public registry needs review policy and
capability surfacing in the install UX before it needs more crypto.**

### 2. Typosquatting

*Attack*: publish `bokoking`, `b0oking` or `payments-secure` hoping
a consumer mistypes `booking`/`payments` (classic npm/PyPI shape).

*Present* (rc3): `validate_module_name` (shape, 2–64 length, no
trailing/doubled hyphens, reserved names such as `whole`,
`registry`, `official`, `admin` refused) and `typosquat_warnings`
(confusable folding — hyphens, `0→o`, `1→l`, `5→s`, `rn→m`, `vv→w` —
plus Damerau edit distance 1, distance 2 for longer names, and
prefix-extension). The hosted publish endpoint refuses a similar
name with structured `409 typosquat_warning` until the publisher
resends with `acknowledge_similar: true`; the warning is returned in
the publish response either way. Exact `use name@version` pins and
provenance-hash pins remove the typo from the loop entirely.

*Gaps*: similarity is heuristic (a determined squatter picks a name
just outside the thresholds, or squats a *future* popular name
first); acknowledgement is self-service, not moderator review; there
is no namespace/scope system (`@maintainer/name`), no trademark or
dispute process, and no install-time "did you mean" prompt.

### 3. Compromised maintainer key / token

*Attack*: steal the bearer token or the HMAC signing key; publish a
backdoored new version of a trusted module; or forge a signed
manifest for a tampered module.

*Present*: publish requires a configured bearer token (an
unauthenticated hosted server is read-only: `403 publish_disabled`);
constant-time token compare; publish never overwrites an existing
name+version (`409 publish_refused`), so a stolen token cannot
silently replace bytes consumers already pinned — it can only add a
new version; consumers who pin version + provenance hash, or enforce
a version floor, are not moved by a new malicious version until they
choose to upgrade; keys are loaded from env/0600 files
(`whole.security.load_key`), never the repo; the 8 shipped modules
are unsigned and make no signature claim.

*Gaps — the big ones*: **HMAC is symmetric.** Anyone holding the
verification key can forge signatures, so "signed" today means
"produced by someone inside the shared-secret circle", not "produced
by maintainer X". There is no per-maintainer account, no ownership
record for a module name (any bearer holder can publish a new
version of *any* existing name), no key rotation/revocation, no
2FA, no publish audit log, no yank/takedown mechanism. Server-side
signing (`registry_signing_key`) concentrates trust further: the
server signs whatever passed the gate, so a compromised server can
sign malicious modules that consumers will accept. Before any public
launch this needs asymmetric maintainer keys (the per-node Ed25519
work in `whole/node_identity.py` is the obvious seed), name
ownership, and a revocation story.

### 4. Replay / rollback

*Attack*: serve an old, known-vulnerable version as if current
(mirror/CDN/server compromise, or a malicious registry), or replay a
previously valid signed manifest after a fix shipped. Signatures do
not expire, so an old signed version verifies forever.

*Present* (rc3): consumer-side `min_version` floor and
`pinned_content_hash` on both local `install` and
`registry_install_http`, checked before anything is written
(`R009` / `409 rollback_rejected`); installing over a newer
installed version is refused as a rollback unless explicitly
allowed; same name+version with different contents is refused
everywhere; publishing a version below the highest hosted version
returns an explicit backport warning. The signed demo
(`whole.hosted.signed_registry_demo`) proves the floor rejecting
1.0.0 under a 1.1.0 floor.

*Gaps*: **a fresh consumer with no lockfile, floor or pin cannot
detect a rollback at all** — `check_rollback` is an honest no-op
without prior knowledge. There is no signed freshness/expiry, no
transparency log (à la Sigstore/Rekor) proving which versions exist
and in what order, no "latest" pointer signed separately from the
module, and no lockfile format wired into the CLI yet. Replay of
sync events is a separate surface (HMAC-signed envelopes when
configured; see SECURITY-MODEL).

### 5. Dependency confusion

*Attack*: a product depends on a private/internal module name; an
attacker publishes the same name publicly at a higher version; a
resolver that prefers the public registry/highest version silently
substitutes it. Or: a dependency range (`^1.0.0`) resolves to a
newer, compromised release than the author tested.

*Present*: dependencies are exact name+version or explicit semver
ranges resolved by `whole.evolution` with a visible resolution plan;
expansion is from one named local registry directory — there is no
implicit public fallback, no merging of registries, and an unpinned
name with multiple local versions refuses as ambiguous (`R007`)
instead of picking the highest; dependency cycles refuse; a module
and its dependencies colliding on node ids refuse (`R002`).

*Gaps*: no namespaces/scopes to separate private from public names,
no lockfile pinning the resolved closure by hash, ranges still allow
a future compromised release inside the range, and
`install_from_hosted` does not yet pass the resolved exact version
to the fetch (hook reported for the evolution lane), so multi-version
hosted installs can fail ambiguous rather than fetch the planned
version. If a public registry ever coexists with private ones,
scoped names + lockfiles are prerequisites, not enhancements.

### 6. DoS / abuse

*Attack*: flood publish (each publish runs checker+simulator — a
CPU amplifier), flood fetch/list (listing re-verifies every module),
upload huge payloads/modules, mint unlimited module names, slow-loris
connections, request-smuggling shapes.

*Present* (rc3, on top of the existing global per-IP limiter,
origin/Host guard, secure headers, 30s socket timeout, body-framing
refusals): separate per-client (IP + bearer fingerprint)
fixed-window limits for publish (default 30/min) and registry fetch
(default 300/min) with structured `429 rate_limited`,
`retry_after_seconds` and `Retry-After`; publish payload cap
(default 4 MiB), decoded module cap (2 MiB), file-count cap (64) and
module-count cap (1000 distinct names) with structured `413
payload_too_large` / `module_limit_exceeded`; name/version/path
validation before any gate work; abuse checks use a cheap directory
scan, never the verification gate; client-side download caps and
redirect refusal already existed.

*Gaps*: limits are per-process memory (no shared limiter across
replicas, reset on restart); per-client identity is IP+fingerprint
of a *shared* token, so NATs share a bucket and a token holder can
spread across IPs; `GET /registry/modules` still re-runs the full
gate for every module on every call (fetch limiter bounds the rate,
but one call is O(registry) CPU — needs an index/cache); no
proof-of-work/captcha/account-age friction; no bandwidth quotas on
fetch responses; the publish gate itself has no per-module CPU
budget (a pathological fragment could make checker/simulator slow —
bounded only by the size caps). None of this has been load-tested;
defaults are reasoned, not measured.

### 7. Metadata privacy

*Attack*: learn who publishes/consumes what, when; scrape author
identities; fingerprint consumers by which modules/versions they
fetch; leak server filesystem paths or token material in errors.

*Present*: registry routes require the bearer token when configured
(only `/health` is open, and its detail is auth-gated); error
responses do not leak server registry paths; client errors carry
host only, never credential-bearing URLs; rate-limit keys store a
token fingerprint hash, not the token; server request logging is
disabled in-process; manifests contain only what the publisher put
in them.

*Gaps*: anyone with the shared token can list every module and its
author/license/contracts (no per-module visibility/ACL); fetch
patterns are visible to the server operator and any TLS-terminating
proxy (the hosted server itself is plain HTTP — TLS is the
deployer's reverse-proxy job and is not provided); `author` is
free-text and may contain personal data the publisher later regrets,
with no redaction/unpublish path; no privacy policy, retention or
deletion story exists because no public service exists.

## Summary table

| Threat | Mitigated today | Still open before public launch |
|---|---|---|
| Malicious module | Gate, contracts, hashes, no code exec, consumer re-verify | Review policy, capability lint/UX, reputation |
| Typosquatting | Name rules, similarity warning + acknowledgement, pins | Namespaces, moderation/disputes, install prompts |
| Compromised key | No overwrite, pins/floors, fail-closed publish | Asymmetric maintainer identity, ownership, rotation/revocation, audit log, yank |
| Replay/rollback | Floor + hash pin, downgrade refusal | Freshness, transparency log, CLI lockfile |
| Dependency confusion | Single registry, exact pins, ambiguity refusal | Scopes, closure lockfile by hash |
| DoS/abuse | Publish/fetch limits, size/count caps, structured 429/413 | Shared limiter, list index/cache, gate CPU budget, load testing |
| Metadata privacy | Auth-gated registry, no path/token leakage | ACLs, TLS story, retention/deletion policy |

## Honest bottom line

The local/hosted registry is ready to be *operated by people who
already trust each other* (a team LAN, a classroom, a single
maintainer rehearsing releases — see `signed_registry_demo`).
It is not ready to accept publishes from the public: identity,
ownership, revocation and review are missing, and HMAC signing must
not be marketed as maintainer authenticity. The rc3 work closes the
mechanical abuse holes (limits, caps, name checks, rollback floors)
so that the remaining blockers are the genuinely hard social/crypto
ones, named above rather than hidden.
