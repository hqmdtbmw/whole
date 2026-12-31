# Whole for VS Code (skeleton, local only)

Syntax highlighting for `.whole` files plus editor intelligence from
the Whole language server (`whole lsp`): checker diagnostics with
repairs, hover docs, completion (constructs, keys, declared names,
types), go-to-definition, canonical formatting and an outline.

Nothing here is published. There is no marketplace listing and no
`.vsix` release; the extension is a local skeleton with zero npm
dependencies (the LSP client in `extension.js` is hand-rolled over
stdio, no `vscode-languageclient` to bundle).

## Run it locally

1. Make the language server runnable. Either install the package so
   the `whole` CLI is on your PATH:

   ```bash
   cd whole-lang
   pip install -e .
   whole lsp --help   # sanity check; Ctrl-C to stop
   ```

   or skip the install and point the extension at the checkout
   (settings below).

2. Launch VS Code with the extension in development mode:

   ```bash
   code --extensionDevelopmentPath="$PWD/editors/vscode" examples/barbershop.whole
   ```

   Or symlink/copy `editors/vscode` into `~/.vscode/extensions/`
   (name the folder e.g. `whole-lang-0.5.0`) and restart VS Code.

3. Open any `.whole` file. Highlighting works immediately; diagnostics
   and the rest appear once the server starts. Try
   `examples/broken.whole` to see the checker refuse a fragment in
   the editor, with the repair in each diagnostic.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `whole.lsp.enabled` | `true` | Start the language server. Highlighting works without it. |
| `whole.lsp.command` | `"whole"` | Server command. |
| `whole.lsp.args` | `["lsp"]` | Server arguments (LSP over stdio). |
| `whole.lsp.cwd` | `""` (first workspace folder) | Server working directory. |

Running from a checkout without installing:

```jsonc
{
  "whole.lsp.command": "python3",
  "whole.lsp.args": ["-m", "whole.lsp"],
  "whole.lsp.cwd": "/path/to/whole-lang"
}
```

Command: **Whole: Restart Language Server** (also runs automatically
when `whole.lsp.*` settings change). Server stderr goes to the
"Whole" output channel.

## What you get

- **Diagnostics** — the same W000–W019 checker as `whole check`,
  ranged on the offending node, repair text included.
- **Hover** — construct and field docs; node summaries on names and
  references.
- **Completion** — construct kinds at top level, field keys inside a
  block (required marked), declared actor/journey/design/operation
  names where references belong, type names and modifiers in typed
  `fields:`/`input:` lists, targets in `targets:`.
- **Go to definition** — references (actor, steps, journeys, design,
  `extends`, effect entities) jump to their declaration.
- **Format document** — the canonical `whole fmt` formatting.
- **Outline** — one symbol per block, fields as children.

## Honest limits

- Skeleton, not a published extension: no icon, no marketplace
  metadata polish (`publisher` in `package.json` is a placeholder),
  no `.vsix` packaging tested. Packaging would be `vsce package`
  after fixing the publisher and adding an icon.
- The client does full-document sync only and implements the LSP
  subset the server offers: no semantic tokens, code actions,
  rename, references, or incremental sync.
- `use <capability>` lines are highlighted and do not error, but the
  server does not expand the registry, so references into an expanded
  capability can be flagged in the editor while `whole check`
  (which expands) passes. The CLI is the authority there.
- One server process per window; multi-root workspaces use the first
  folder as the server working directory.
