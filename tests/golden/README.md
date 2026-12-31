# Golden generated-output hashes

`manifest.json` pins SHA-256 + byte length of the generated web app
(`whole.generator.web_app`) and the API/MCP manifests
(`whole.generator.manifests`, canonical JSON) for the 8 clean
examples: barbershop, clinic, crownry, inventory, logistics,
lvnchess, school-fees. `broken.whole` is the refusal fixture and is
excluded. Each entry also hashes the example source, so an example
edit is distinguishable from a generator change.

Generation is deterministic, so a hash mismatch means something real
changed. `tests/test_v10_compat.py` asserts the committed manifest
matches a fresh computation.

## Regenerating

After an *intentional* example or generator change (including another
lane changing the crownry example or generator seeding):

```bash
python3 tests/golden/regenerate.py          # rewrite manifest.json
python3 tests/golden/regenerate.py --check  # verify only, exit 1 on drift
```

Review the manifest diff like code and commit it with the change that
caused it. Never hand-edit hashes.
