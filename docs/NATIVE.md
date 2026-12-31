# Whole Native

One graph, installed products. `whole native <file.whole>` generates
everything that can be generated locally with the Python standard
library — and says, per target, exactly what still needs a platform
toolchain, a developer account, signing, fees and store review.
Nothing here downloads, installs, compiles, signs or submits
anything.

Generation is two steps on the same output directory (the CLI order
matters):

```python
from whole.native import generate_native
from whole.native_assets import generate_native_assets

generate_native(graph, out, external_assets=True)   # PWA, stubs, checklists
generate_native_assets(graph, out)                  # icons, store, desktop
```

## What is generated

### PWA (`pwa/`, from `whole/native.py` + `whole/native_assets.py`)

- `index.html` (+ `app.css`/`app.js` under a strict CSP when
  external assets split cleanly; `--single-file` keeps the inline
  page), `manifest.webmanifest` (name, short_name, `id`, start_url,
  scope, `display: standalone`, theme/background from the design
  tokens, description from the product outcome), `sw.js`
  (cache-first app shell, navigation fallback to the cached shell
  then `offline.html`), `icon.svg`, `offline.html`.
- PNG icons: `generate_native` alone emits only the SVG, which is
  **not** enough for Chrome installability. `generate_native_assets`
  then writes `pwa/icon-192.png`, `pwa/icon-512.png` and
  `pwa/icon-maskable-512.png` *inside* `pwa/` (the hosted unit),
  merges them into the manifest and adds them to the service-worker
  precache. Regenerate in CLI order — native after assets would
  revert the manifest to SVG-only. A full PNG set (48–1024 +
  maskable) also lands in `icons/` for the stores and wrappers.

### iOS / Android operation stubs (`ios/`, `android/`)

One stub per graph operation, typed from the declared inputs:

| Whole type | Swift (AppIntents) | Kotlin (AppFunctions-style) |
|---|---|---|
| Text / Email / Phone / Id / Status / Enum[…] | `String` | `String` |
| Money | `Decimal` | `Long` (minor units, never float) |
| Quantity / Integer | `Int` | `Int` |
| Decimal | `Double` | `Double` |
| Boolean | `Bool` | `Boolean` |
| Date / DateTime / Time | `Date` | `LocalDate` / `LocalDateTime` / `LocalTime` |
| TimeRange | `String` (ISO interval) | `String` (ISO interval) |
| Url | `URL` | `String` |
| File | `IntentFile` | `String` (URI reference) |
| `List<X>` | `[X]` | `List<X>` |
| entity/actor reference, untyped | `String` (identifier) | `String` (identifier) |
| `… optional` modifier | `T?` | `T? = null` |

- Swift: one `struct <Operation>Intent: AppIntent` per operation
  with `@Parameter` per input, plus a `WholeAppShortcuts:
  AppShortcutsProvider` registering every intent.
- Kotlin: one `suspend fun` per operation in `WholeAppFunctions`.
  The `androidx.appfunctions` surface is still evolving, so the
  `@AppFunction` annotation is a documented TODO to add against the
  pinned library version, not a guessed import.
- **Consent-gated operations are marked.** When a `consent` node
  lists an operation (or the operation declares `consent:`), the
  Swift stub carries `static let wholeConsentGates = ["<Consent>"]`
  and the Kotlin function carries `@ConsentGated("<Consent>")`;
  both document the consent's actor/limits/revocability and put a
  `CONSENT GATE` check marker in the body. Ungated operations carry
  an explicit empty gate list in Swift, so "not gated" is stated,
  not implied. Every body is still a TODO wired to no API.

### Desktop wrappers (`desktop/`, scaffolds only)

- **Electron** (`desktop/electron/`): `package.json` (name, version,
  `main`, start/dist scripts, electron + electron-builder
  devDependencies, `build.appId`/`productName`/`files`,
  `extraResources` copying the whole `../../pwa` shell into
  resources — index.html alone breaks external-asset builds —
  win/mac/linux targets with icons, mac `hardenedRuntime` +
  entitlements), sandboxed `main.js` (contextIsolation on,
  nodeIntegration off, sandbox on, web permissions denied by
  default, external navigation handed to the system browser,
  packaged `process.resourcesPath/pwa` vs dev `../../pwa` path),
  empty-by-design `preload.js`, `entitlements.mac.plist`, README.
- **Tauri** (`desktop/tauri/`): `tauri.conf.json` (productName,
  version, identifier, `build.frontendDist`, labelled `main`
  window, CSP from `default-src 'self'`, active bundle with icons),
  `Cargo.toml` (tauri + tauri-build), `build.rs`
  (`tauri_build::build()` — required by `generate_context!`),
  `capabilities/default.json` (Tauri v2 permission grant for the
  main window, least privilege `core:default` only), `package.json`
  (@tauri-apps/cli + dev/build scripts), `src/main.rs`, README.
  The directory is **src-tauri-shaped**: move it to
  `<project>/src-tauri/` adjusting the `../../` paths, or point the
  Tauri CLI at its config explicitly.
- **Version and bundle id sync**: declare them once in the product
  block — `version: "2.3.4"`, `bundle_id: "com.acme.shop"` — and
  every scaffold config (Electron package.json, Tauri conf,
  Cargo.toml, Tauri package.json) takes that one value. Without a
  declaration the defaults are `0.1.0` and the honest placeholder
  `com.example.<slug>`, which the audit warns about.

### Also generated

`deeplinks.json` (operation/journey/surface routes, universal-link
and app-link notes), `checklists/{windows,macos,linux,ios,android}.md`,
`store/` listing metadata + screenshot spec + privacy/data-safety
draft + release notes, `toolchain-report.json` (what this machine
actually has), and the two manifests (`native-manifest.json`,
`native-assets-manifest.json`) recording status and honest limits.

## Audits (rc3)

Three programmatic completeness audits. Each returns
`{"ok", "errors", "warnings", …details}`: errors are structural
gaps a generator fix can close; warnings are honest gates
(placeholder identifiers, unpinned `*` dependencies, HTTPS hosting,
signing) that no local generator may paper over.

```python
from whole.native import audit_pwa, audit_operation_stubs
from whole.native_assets import audit_desktop_scaffold

audit_pwa(out, graph)               # manifest, icons, SW precache
audit_operation_stubs(graph, out)   # ops vs Swift/Kotlin stubs
audit_desktop_scaffold(out, graph)  # Electron + Tauri completeness
```

- `audit_pwa` checks the manifest (name/short_name/id, start_url,
  scope, installable display, theme/background colours, PNG icons
  at 192 and 512 with files present and IHDR dimensions matching,
  maskable 512), the index page (manifest link, theme-color,
  service-worker registration inline or in `app.js`), and the
  service worker (install/activate/fetch handlers, versioned cache
  name, precache covering **every** emitted asset except `sw.js`
  itself, every precache entry present on disk, navigation offline
  fallback). With a graph, name and colours must match it. It
  **fails on native-only output** (SVG icon only) until the assets
  step merges the PNGs — that is the honest installability state.
- `audit_operation_stubs` parses the emitted Swift/Kotlin and
  compares against the graph: exactly one intent/function per
  operation (extras are errors), one correctly typed parameter per
  input, App Shortcut registration per intent, and consent marking
  exactly matching the graph's consent nodes.
- `audit_desktop_scaffold` checks every required file/field listed
  under Desktop wrappers above, that entry points, frontendDist,
  extraResources and icon paths resolve to real files, and that
  version and bundle id are single-valued and synced with the
  graph. A scaffold generated without the PWA/icons fails honestly
  (unresolvable entry/icon paths).

Verified on every example (combined CLI-order output, external
assets; single-file mode also passes). "PWA errors" is
native-only → after the assets merge:

| Example | Ops | Inputs | Consent-gated ops | PWA errors | Desktop audit | Stub audit |
|---|---|---|---|---|---|---|
| barbershop.whole | 3 | 6 (3 typed) | 0 | 2 → ok | ok (7 warnings) | ok |
| clinic.whole | 4 | 9 (7 typed) | 1 (BookAppointment) | 2 → ok | ok (7 warnings) | ok |
| crownry.whole | 39 | 165 (165 typed) | 8 | 2 → ok | ok (7 warnings) | ok |
| inventory.whole | 4 | 10 (7 typed) | 1 (AddProduct) | 2 → ok | ok (7 warnings) | ok |
| logistics.whole | 11 | 31 (31 typed) | 4 | 2 → ok | ok (7 warnings) | ok |
| lvnchess.whole | 23 | 93 (93 typed) | 4 | 2 → ok | ok (7 warnings) | ok |
| school-fees.whole | 8 | 31 (31 typed) | 4 | 2 → ok | ok (7 warnings) | ok |
| tinyos.whole | 10 | 17 (17 typed) | 0 | 2 → ok | ok (7 warnings) | ok |

The 7 desktop warnings on every example are the same honest gates:
unpinned Electron/Tauri/CLI dependencies (`*`), Tauri style
`'unsafe-inline'`, the src-tauri-shaped layout, the `com.example`
placeholder bundle id, and "no wrapper binary was built".

Tests: `python3 -m unittest tests.test_native_rc3` (plus
`tests.test_native`, `tests.test_native_assets`).

## What remains gated

None of this is done by Whole, and the generated checklists say so
per target:

- **Toolchains**: Xcode/macOS for iOS and macOS signing; Android
  Studio + JDK + SDK for Android; Node + an npm install for
  Electron; Rust/cargo + Tauri CLI + per-OS webview prerequisites
  for Tauri. `probe_toolchains()` / `assess_platforms()` report what
  the current machine can actually reach. The Swift/Kotlin stubs
  and wrapper scaffolds are **not compiled here** — a stub that
  passes the audit is structurally complete, not proven to compile
  against a future SDK.
- **Accounts and fees**: Apple Developer Program, Google Play
  Console, Microsoft Partner Center (check current prices). No
  account was created and no fee was paid.
- **Signing**: Apple signing/provisioning + notarization (Developer
  ID or Mac App Store), Android upload keystore + Play App Signing,
  Windows code-signing (SmartScreen), Linux GPG/store signing.
  Placeholder bundle ids and unpinned dependency versions must be
  replaced/pinned by a human first.
- **Stores and review**: App Review, Play review, Microsoft
  certification, Flathub/Snap review; privacy labels/data-safety
  (the generated declaration is a draft with open questions),
  screenshots captured from the real app (the generated file is a
  spec), hosted privacy-policy and support URLs.
- **Hosting**: the PWA needs HTTPS (or localhost) for install
  prompts and service workers; deep-link verification needs
  `apple-app-site-association` / `assetlinks.json` on a domain you
  control. Deep links only route — actor permissions, input
  validation, consent checks and failure branches still belong to
  the app/API, exactly as declared in the graph.
