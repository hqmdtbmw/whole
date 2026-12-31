# iBOG flagship hook — Whole product bundles

Whole is the open-source graph language; iBOGin is the environment
where agents build and run Whole products for busy people who want to
run a business without using a computer. The full design (architecture,
MCP/agent interface, hosted runtime/sync/registry-verification revenue
surfaces, consent/identity alignment, open-source vs hosted split,
phased plan, risks, decisions) lives in the flagship spec:
`IBOG-FLAGSHIP.md` in the Whole goal files. This page covers the part
that exists in this repo today: the local bundle hook.

## The bundle

`whole/ibog_hook.py` converts one checked Whole product into a single
deterministic JSON bundle (`whole.ibog.bundle` v1) that an iBOG
environment can import, host, sync and verify — and converts it back,
refusing anything that does not re-validate. Local only: no network,
no iBOG software touched, standard library only.

A bundle carries:

- the canonical graph plus the `.whole` source it came from;
- the operations manifest: MCP tools plus per-operation actor, input,
  effect, failure/offline branches, money flag and consent coverage;
- the consent/policy summary: consent nodes, policies, budgets, open
  unknowns, money operations, and explicitly the money operations
  **without** a consent node (default-deny stated up front);
- synthetic demo data generated from entity field types, labelled
  synthetic — preview/onboarding only, never real customer data;
- checker diagnostics: export refuses errors, warnings (open
  unknowns, money without consent) travel in the bundle, never hidden;
- SHA-256 integrity over every section and the whole bundle. Export
  is deterministic (no timestamps), so registry verification is
  re-export-and-compare.

Import re-runs the checker, cross-checks the manifest and consent
summary against the graph semantically (recomputed hashes cannot
smuggle an undeclared operation), verifies every hash, and rejects
raw secret-shaped values anywhere in the bundle — references such as
`env:NAME` only.

## Use

```bash
python3 -m whole.ibog_hook export examples/inventory.whole --out cornershop.ibog.json
python3 -m whole.ibog_hook validate cornershop.ibog.json
python3 -m whole.ibog_hook import cornershop.ibog.json --out graph.json
```

Or from Python: `export_bundle(source_or_graph)`,
`validate_bundle(bundle)` (never raises; returns diagnostics with
repairs), `import_bundle(bundle_or_json)`, `export_file` /
`import_file`. `strict=True` refuses warnings as well as errors.
Sources with `use <capability>` lines must be expanded first (export
the expanded graph); a bundle carries the whole product, not
unresolved references.

The CLI is wired (rc5): `whole ibog-export <file.whole> [--out
bundle.json] [--strict]`, `whole ibog-validate <bundle.json>`,
`whole ibog-import <bundle.json> [--out file.whole]`.

## Honest limits

Integrity is tamper-evidence, not publisher identity (signatures and
attestation exist in `whole/attestation.py`; wiring them to bundles is
later-phase work). Demo data is type-shaped, not business-realistic.
Both shipped examples currently list a money operation without a
consent node (Barbershop `Pay`, CornerShop `TakePayment`) — the
checker warning working as designed, surfaced in every bundle, and a
gate that must be empty before hosted money movement.

Tests: `tests/test_rc5_ibog.py` (round-trip on Barbershop and
CornerShop, determinism, tamper/drift/secret refusals, CLI entry).
