# Release attestation: bundle → SBOM → statement → signature

`whole/attestation.py` (rc4) binds a release bundle built by
`whole.release.build_release` to a signed in-toto/SLSA-*shaped*
attestation, so one verification call checks the whole chain
instead of trusting each file separately:

```
bundle bytes ──► member digests (attestation subjects, exact set)
             ──► SBOM.spdx.json cross-checked against the members
                 and RELEASE-MANIFEST.json's sbom.sha256
             ──► attestation statement (builder id, materials incl.
                 every .whole graph hash, nonce, issued/expiry)
             ──► signature (Ed25519 or HMAC-SHA256, reused machinery)
```

Stdlib only, zero dependencies, local only: nothing here publishes,
uploads, or contacts a network. Companions:
[SECURITY-MODEL.md](SECURITY-MODEL.md),
[REGISTRY-THREAT-MODEL.md](REGISTRY-THREAT-MODEL.md).

## What "shaped" means, honestly

The statement uses the in-toto Statement v1 fields (`_type:
https://in-toto.io/Statement/v1`, `subject[]` with
`digest.sha256`, `predicateType:
https://slsa.dev/provenance/v1`) and the SLSA provenance v1
predicate layout (`buildDefinition.buildType /
externalParameters / resolvedDependencies`,
`runDetails.builder.id`, `runDetails.metadata.invocationId`).
Fields SLSA has no slot for — bundle name/digest, SBOM digest,
`issued_at`/`expires_at`, replay `nonce` — live in a signed
`predicate.whole` extension.

It is **not** a DSSE envelope (the statement is plain JSON in the
envelope, not base64 payload bytes), it has **not** been run
through an external in-toto/SLSA verifier, and it claims **no
SLSA level**. The statement is a signed claim by whoever holds the
signing key; it proves the bytes match what that key signed, not
that the build was hermetic, reproducible, or done by a particular
human. `whole verify-reproducible` and the release bundle's own
`SHA256SUMS` remain separate, complementary checks (chain
verification also runs `whole.release.verify_bundle`).

## Signing: reused crypto, two schemes

No new cryptography was written for this module.

- **Ed25519 (preferred)** — `whole.node_identity.NodeIdentity`
  signs a domain-separated canonical form
  (`whole-attestation/1` + NUL + canonical statement bytes). The
  signature `keyid` is the public-key fingerprint
  (`SHA256:<hex>`). Verification requires the builder's public key
  **pinned out-of-band** (`public_key=` or
  `trusted_public_keys={builder_id: key}`); the key embedded in
  the envelope is informational, must match the pin, and is never
  trusted on its own. Pure-Python Ed25519 is not constant-time and
  has had no independent audit — see the limits in
  `whole/node_identity.py` and SECURITY-MODEL.md.
- **HMAC-SHA256** — `whole.security.sign_manifest` /
  `verify_manifest`, the same machinery registry manifests use,
  over the envelope core so format + payload type act as domain
  separation. HMAC is symmetric: anyone who can verify can forge.
  It is a shared-secret integrity gate inside a trusted circle,
  **not** maintainer identity (registry threat 3). `keyid` is a
  caller label, never key material.

Keys come from a 0600 node-identity key file
(`NodeIdentity.load`) or an environment variable / 0600 file via
`whole.security.load_key`. Never commit a key, never log one.

## Walkthrough: signed release verification demo

`signed_release_demo(work_dir)` builds a minimal Whole tree in a
temp directory, builds a real bundle with
`whole.release.build_release`, attests and Ed25519-signs it with an
ephemeral demo identity, verifies the full chain, then flips one
byte in `examples/demo.whole`, rewrites the tarball, and verifies
again. The clean bundle must pass; the flipped one must fail with
structured diagnostics (A011 subject digest, A014 graph material,
A012 bundle checksums). The demo key is generated on the spot, so
it proves mechanics only and anchors no trust.

```bash
python3 -m whole.attestation demo
# {"ok": true, "verify_ok": true, "tampered_ok": false,
#  "tampered_errors": ["A012", "A011", ...], ...}
```

The same flow by hand, with a real builder identity:

```python
from whole.attestation import attest_bundle, verify_chain
from whole.node_identity import NodeIdentity

identity = NodeIdentity.load("builder.key")   # 0600 key file
attested = attest_bundle(
    "release/whole-1.0.0.tar.gz",
    "release/whole-1.0.0.attestation.json",
    identity=identity,          # builder_id: whole-node:<node_id>
    ttl_seconds=30 * 24 * 3600) # freshness window; omit = archival

# Consumer side: pin the builder key out-of-band, pin the release.
report = verify_chain(
    "release/whole-1.0.0.tar.gz",
    "release/whole-1.0.0.attestation.json",
    public_key="<builder public key, hex or base64url>",
    require_expiry=True,
    expected_version="1.0.0",
    min_version="1.0.0-rc1",    # rollback floor
    seen_nonces=already_accepted_nonces)   # your persisted set
assert report["ok"], report["errors"]
already_accepted_nonces.add(report["signature"]["nonce"])
```

Subjects are the tarball itself plus **every** bundle member under
its `whole-<version>/` prefix, so adding, removing, or flipping
any member breaks verification. Materials
(`resolvedDependencies`) are every `.whole` graph in the bundle
plus `SBOM.spdx.json`, `RELEASE-MANIFEST.json`, and `SHA256SUMS`,
each with its sha256; caller-supplied `extra_materials` are signed
claims (external `uri`s are not fetched or checked — local only).
The SBOM link is checked three ways: the attested SBOM digest
matches the member, the manifest's `sbom.sha256` matches the
member, and every SBOM file entry naming a bundle member matches
that member's digest, with every payload member required to appear
in the SBOM. SBOM entries naming non-members (toolchain inputs)
are counted in the report (`sbom.not_in_bundle`), not silently
trusted.

## Threat-model gaps closed here (rc4)

Three concrete gaps from the two threat documents are closed
locally in this module, each with tests in
`tests/test_rc4_security.py`:

1. **Expiry / replay** — registry threat 4: *"Signatures do not
   expire, so an old signed version verifies forever"* and *"no
   signed freshness/expiry"*. Statements carry `issued_at`,
   optional `expires_at` (from `ttl_seconds`), and a random replay
   `nonce` (also the SLSA `invocationId`). Verification enforces
   expiry and not-before with a clock-skew allowance (default
   300s), refuses a nonce in the caller's `seen_nonces`, can
   require an `expected_nonce` challenge, and with
   `require_expiry=True` refuses non-expiring attestations.
   Archival verification of an old release may still accept a
   no-expiry statement — deliberately, with a warning in the
   report, never silently. `expected_version` / `min_version`
   (prerelease-aware: `1.0.0-rc3 < 1.0.0`) /
   `expected_bundle_sha256` pins give a consumer the prior
   knowledge a rollback check needs.
2. **Count/size caps** — registry threat 6 (DoS/abuse: unbounded
   payloads, file counts, gate CPU). Caps are enforced on build
   and on verify, from tar headers / list lengths before hashing
   where possible: 10,000 subjects, 10,000 materials, 10,000
   bundle members, 512-byte names, 4 MiB attestation JSON, 64 MiB
   per member, 256 MiB total uncompressed members, 64 JSON depth
   levels. The rc3 bundle (124 members) sits two orders of
   magnitude under the caps.
3. **Canonical-JSON digest stability** — parser differentials are
   how two honest verifiers end up digesting different bytes.
   Signing/digest bytes use a strict canonical form (sorted keys,
   fixed separators, UTF-8) that refuses floats (incl.
   NaN/Infinity), non-string keys, tuples/bytes/sets, and lone
   surrogates; parsing an attestation file rejects duplicate
   object keys and non-finite numbers instead of keeping the last
   value. For every accepted value the strict form is byte-equal
   to `whole.node_identity.canonical_bytes` and the
   `whole.security` HMAC canonicalisation (tested), so the reused
   signing machinery signs exactly the documented bytes.

## Structured errors

Verification never raises on tampered or hostile input: it returns
`{ok: False, errors: [{code, severity, node, line, message,
impact, repair}, ...]}` in checker shape, reporting every problem
found in one pass. Build-time programmer errors raise
`AttestationError` carrying the same diagnostic.

| Code | Meaning |
|---|---|
| A001 | malformed envelope/statement/name/digest |
| A002 | signature missing (or not exactly one) |
| A003 | signature invalid: tampered statement or wrong key |
| A004 | untrusted/wrong key: keyid or embedded key ≠ pinned key |
| A005 | expired, or no expiry where one is required |
| A006 | issued in the future (beyond clock skew) |
| A007 | replayed nonce |
| A008 | nonce ≠ expected challenge nonce |
| A009 | missing subject: bundle member not attested |
| A010 | unexpected subject: attested, absent from bundle |
| A011 | subject/bundle digest mismatch (flipped byte) |
| A012 | bundle invalid/unreadable (incl. `verify_bundle` failure) |
| A013 | SBOM mismatch (manifest, member, or entry disagreement) |
| A014 | material missing or digest mismatch (graph changed) |
| A015 | cap exceeded (subjects/materials/members/bytes/depth) |
| A016 | version pin/floor refused (rollback) |
| A017 | non-canonical value (float, duplicate key, surrogate…) |
| A018 | trust-anchor/signing-key configuration error |

## rc3 bundle, checked read-only

The `release/whole-1.0.0-rc3.tar.gz` bundle already in the tree
fits this format with no changes: attesting it in memory with an
ephemeral key and verifying the chain (read-only; nothing in
`release/` was written) passes — 124 members, 125 subjects
checked, 23 materials checked (20 `.whole` graphs + SBOM +
manifest + SHA256SUMS), SBOM 209 entries of which 121 payload
entries match members exactly and none are missing. Two honest
observations from that check: the rc3 SBOM lists 24 registry files
twice (identical digests; counted as `duplicate_entries`, a
conflicting duplicate would be A013), and 64 SBOM entries describe
`toolchain/…` inputs that are not bundle members (counted, not
verified). This proves the chain mechanics fit rc3; it does **not**
prove rc3 was signed by a maintainer — no attestation shipped with
rc3, and the check used a throwaway key. A real rc4 attestation
needs the builder key pinned and distributed out-of-band.

## Remaining gaps (not closed here)

- **No transparency log.** Nothing proves which attestations
  exist or in what order (no Rekor/Sigstore equivalent). A signer
  can issue two different attestations for one version to two
  consumers and neither can detect it from the files alone.
- **No PKI, revocation, or rotation wiring.** Builder trust is a
  pinned key distributed out-of-band. `whole.node_identity` has
  rotation statements, but attestation verification does not yet
  consume them; a compromised builder key means re-pinning by
  hand. The seed sits in a plaintext 0600 file.
- **Fresh-consumer rollback is still undetectable without prior
  knowledge.** Expiry, floors, and pins help only a consumer who
  sets them; with none set, an old signed release verifies. That
  is stated in the report warnings, not hidden.
- **Nonce persistence and clock trust are the caller's.**
  `seen_nonces` is read, never stored; forget to persist it and
  replay protection is gone. Expiry trusts the verifier's clock.
- **HMAC remains symmetric** and **pure-Python Ed25519 remains
  non-constant-time** with no independent audit (SECURITY-MODEL.md
  known limits). One signature only: no threshold/multi-sig.
- **The build itself is not attested.** `buildDefinition` is the
  signer's claim; there is no hermetic-builder proof, no
  environment capture, and external materials are unchecked.
  Maintainer identity, name ownership, review policy, and
  capability linting (registry threats 1–3) are untouched by
  attestation crypto.
- **Distribution is unsolved.** How the attestation file and the
  pinned builder key reach consumers (and how either is revoked)
  is a release-process decision, not code in this module.

## CLI

Until the coordinator wires `whole/cli.py`, the module CLI is:

```bash
python3 -m whole.attestation attest <tarball> --out <attestation.json> \
    [--builder-id ID] [--ttl-seconds N] \
    (--identity-key-file PATH | --hmac-key-env VAR | --hmac-key-file PATH)
python3 -m whole.attestation verify <tarball> <attestation.json> \
    (--public-key HEX_OR_B64URL | --hmac-key-env VAR | --hmac-key-file PATH) \
    [--expected-version V] [--min-version V] \
    [--expected-bundle-sha256 HEX] [--require-expiry] \
    [--seen-nonce NONCE ...]
python3 -m whole.attestation demo [--work-dir DIR]
```

Each prints the result dict as JSON and exits 0 iff `ok`.
Coordinator wiring spec (1:1, same flags):
`whole attest …` → `attest_bundle(...)` (drop `envelope` from the
printed dict), `whole attest-verify …` → `verify_chain(...)`,
`whole attest-demo …` → `signed_release_demo(...)` (print the
summary shape `main` already produces).
