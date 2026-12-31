"""whole CLI.

  whole check    <file.whole>
  whole context  <file.whole> [--node <Name>] [--budget <chars>] [--json]
                              compact map, or one node + its dependencies,
                              sized for a small agent context window
  whole alive    <file.whole> [--json] [--propose]
                              the product as an organism: senses, memory,
                              immune system, metabolism, unknowns, health;
                              --propose adds adaptation proposals
                              (never auto-applied, consent required)
  whole graph    <file.whole>
  whole simulate <file.whole>
  whole build    <file.whole> [--out dist] [--single-file] [--hashed-assets]
                              (default: external app.css/app.js + strict CSP)
  whole native   <file.whole> [--out dist-native] [--single-file]
  whole serve    <file.whole> [--host 127.0.0.1] [--port 8765]
                              [--db whole.db] [--require-auth]
                              [--require-identity]  per-person identity mode
                              (admin token from WHOLE_IDENTITY_ADMIN_TOKEN env)
  whole mcp                         MCP server over stdio (for agents)
  whole benchmark [examples_dir] [--out BENCHMARK.md]
  whole visual   <file.whole|index.html>   design/anti-slop verification
  whole eject    <file.whole> [--out ejected]   conventional code to own
  whole import   <openapi.json> [--out file.whole]
  whole sync     <file.whole> --db-a a.db --db-b b.db [--node-a X --node-b Y]
  whole registry-list [--registry registry]
  whole registry-verify <name> [--registry registry]
  whole registry-publish <module_dir> [--registry registry]
  whole registry-install <name> --out <dir> [--registry registry]
  whole model-benchmark briefs|dry-run|score ...   (see benchmark/PROTOCOL.md)
  whole playground [--host 127.0.0.1] [--port 8766]  paste .whole, check/simulate/preview
  whole demo [root] [--host 127.0.0.1] [--port 8768]  landing + tour + playground + examples + skins + registry (local only)
  whole systems-check <file.whole>          Whole Systems capability/safety diagnostics
  whole systems-eject <file.whole> [--out dist-systems]  C/Rust/WAT/FFI skeletons
  whole wasm-encode <file.whole> [--out module.wasm]  real .wasm binary (capability gates)
  whole systems-runtime <file.whole> [--out dist-systems]  C runtime + Rust skeleton (shape-checked)
  whole systems-bootimage <file.whole> [--out dist-boot]  boot-image-shaped artifact (NOT a bootable kernel)
  whole benchmark-pilot [run|freeze-hash]   dry pilot scoring pipeline (NOT headline results)
  whole eject-ts <file.whole> [--out dist/ts-server] [--port 8787]  TypeScript server skeleton + JS twin
  whole migrate-sql <old.whole> <new.whole> [--out dist/migration]  forward/rollback SQL DDL
  whole docker <file.whole> [--out .] [--port 8765]  Dockerfile + compose for the runtime
  whole attest <tarball> --out attestation.json (--identity-key-file P | --hmac-key-env V)  sign SBOM attestation
  whole attest-verify <tarball> <attestation.json> (--public-key K | --hmac-key-env V)  verify attestation chain
  whole attest-demo [--work-dir DIR]         signed-release demo (ephemeral key, mechanics only)
  whole ibog-export <file.whole> [--out bundle.json] [--strict]  iBOG flagship bundle export
  whole ibog-validate <bundle.json>          validate an iBOG bundle (never raises)
  whole ibog-import <bundle.json> [--out file.whole]  import an iBOG bundle
  whole import-format <sql|graphql|protobuf|json_schema|csv> <file> [--out file.whole]
  whole export-format <openapi|graphql|sql|typescript|mcp|a2a> <file.whole> [--out file]
  whole adapter-check <adapter.json> [--out file.whole]  legacy adapter validation
  whole resilience <limits|errors|a11y>     resource limits / error / accessibility audits
  whole compat <graph.json>                 schema version + migration report
  whole docs [--out docs-site]                     static docs site from README/AGENTS/examples
  whole hosted <file.whole> [--host 127.0.0.1] [--port 8767] [--db whole.db]
                              [--registry registry]  sync + registry over HTTP
                              (bearer auth from WHOLE_HOSTED_TOKEN env, if set;
                               event signing from WHOLE_SYNC_KEY env, if set)
  whole repair-trial [--out benchmark]             scripted repair-loop evidence (no models)
  whole fmt <file.whole> [--check|--write]          canonical formatting
  whole lsp                                         language server over stdio
  whole diff <old.whole> <new.whole>                graph diff + migration plan (JSON)
  whole resolve <name[@range]>... [--registry registry]  dependency resolution
  whole perf [--scales 1000,5000,10000] [--repeats 3]  scale benchmark (PERF.md)
  whole skins-gallery [--out skins.html]           every component in every skin
  whole browser-verify                             generated apps driven in DOM harness/browser
  whole sbom <build_dir> [--out sbom.spdx.json]    dependency-free SBOM
  whole verify-reproducible <file.whole>           same graph -> byte-identical build
  whole scan-secrets [root]                        credential-shaped string scan
  whole --version                                  toolchain version
  whole doctor [--json]                            environment diagnosis
  whole release <version> [--out DIR]              deterministic release bundle
  whole release-verify <tarball>                   verify a release bundle
  whole benchmark-guard [--update]                 regression guard vs baselines
  whole quality [--strict] [--skip-benchmark]      coverage/mutation/drift gate
  whole backup --db whole.db [--registry registry] --out backups/<date>  hosted backup (signed manifest)
  whole backup-verify <backup_dir> [--require-signature]  verify a hosted backup
  whole restore <backup_dir> --dest restored/ [--overwrite]  restore a verified backup
  whole dashboard <file.whole> --db whole.db [--html dashboard.html]  observability dashboard data
  whole preflight [--db whole.db] [--registry registry] [--host 127.0.0.1]  deployment checklist
  whole serve ... [--multi-tenant] [--require-tenant] [--scheduler]
  whole serve ... [--allow-test-authenticator]     legacy demo auth (warns)
  whole serve ... [--allow-body-tokens]            legacy body tokens (default header-only)
  Any .whole file may contain `use <capability>` lines, expanded from
  --registry (default: ./registry, else ../registry beside the file).
"""
import argparse
import json
import os
import sys

from .parser import parse, ParseError
from .checker import check, errors
from .generator import web_app, manifests
from .simulator import simulate


def _load(path, registry_dir=None):
    if os.path.getsize(path) > 4 * 1024 * 1024:
        raise ValueError(f"{path}: source exceeds 4MiB cap")
    with open(path, encoding="utf-8") as f:
        source = f.read()
    if any(line.strip().startswith("use ") for line in source.splitlines()):
        from .registry import expand_use
        candidates = [registry_dir, "registry",
                      os.path.join(os.path.dirname(os.path.abspath(path)),
                                   "..", "registry"),
                      os.path.join(os.path.dirname(os.path.abspath(path)),
                                   "registry")]
        reg = next((c for c in candidates if c and os.path.isdir(c)),
                   registry_dir or "registry")
        source = expand_use(source, reg)
    return parse(source)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (["--version"], ["-V"], ["version"]):
        from . import __version__
        print(f"whole {__version__}")
        return 0
    if argv[:1] == ["doctor"]:
        from .doctor import diagnose, format_report
        report = diagnose()
        print(json.dumps(report, indent=2, default=str)
              if "--json" in argv else format_report(report))
        return 0 if report.get("ok") else 1
    if argv[:1] == ["perf"]:  # perf has its own flag set
        from .perf import main as perf_main
        return perf_main(argv[1:])
    if argv[:1] in (["ibog-export"], ["ibog-validate"], ["ibog-import"]):
        from .ibog_hook import main as ibog_main
        sub = {"ibog-export": "export", "ibog-validate": "validate",
               "ibog-import": "import"}[argv[0]]
        return ibog_main([sub] + argv[1:])
    if argv[:1] in (["attest"], ["attest-verify"], ["attest-demo"]):
        from .attestation import main as attest_main
        sub = {"attest": "attest", "attest-verify": "verify",
               "attest-demo": "demo"}[argv[0]]
        return attest_main([sub] + argv[1:])
    if argv[:1] in (["backup"], ["backup-verify"], ["restore"],
                    ["dashboard"], ["preflight"]):
        from .hosted_ops import main as hosted_ops_main
        sub = {"backup": "backup", "backup-verify": "verify",
               "restore": "restore", "dashboard": "dashboard",
               "preflight": "preflight"}[argv[0]]
        return hosted_ops_main([sub] + argv[1:])
    ap = argparse.ArgumentParser(prog="whole")
    ap.add_argument("command", choices=[
        "check", "context", "alive", "graph", "build", "simulate",
        "native", "serve",
        "mcp", "benchmark", "visual", "eject", "import", "sync",
        "registry-list", "registry-verify", "registry-publish",
        "registry-install", "model-benchmark", "playground", "docs",
        "hosted", "repair-trial", "fmt", "lsp", "diff", "resolve", "perf",
        "skins-gallery", "browser-verify", "sbom",
        "verify-reproducible", "scan-secrets", "release",
        "release-verify", "benchmark-guard", "quality", "demo",
        "systems-check", "systems-eject", "import-format",
        "export-format", "adapter-check", "resilience", "compat",
        "wasm-encode", "systems-runtime", "systems-bootimage",
        "benchmark-pilot", "eject-ts", "migrate-sql", "docker",
        "attest", "attest-verify", "attest-demo",
        "ibog-export", "ibog-validate", "ibog-import"])
    ap.add_argument("file", nargs="?", default=None,
                    help=".whole file (or examples dir for benchmark)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--db", default=":memory:")
    ap.add_argument("--require-auth", action="store_true")
    ap.add_argument("--require-identity", action="store_true")
    ap.add_argument("--identity-admin-token-env",
                    default="WHOLE_IDENTITY_ADMIN_TOKEN")
    ap.add_argument("--read-override-role", action="append", default=[])
    ap.add_argument("--write-override-role", action="append", default=[])
    ap.add_argument("--registry", default=None)
    ap.add_argument("--db-a", default=None)
    ap.add_argument("--db-b", default=None)
    ap.add_argument("--node-a", default="node-a")
    ap.add_argument("--node-b", default="node-b")
    ap.add_argument("--brief", default=None)
    ap.add_argument("--kind", default=None)
    ap.add_argument("--metadata", default=None)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--allow-body-tokens", action="store_true")
    ap.add_argument("--audit", action="store_true",
                    help="native: run PWA/desktop/stub audits")
    ap.add_argument("--single-file", action="store_true",
                    help="inline CSS/JS (legacy single-file build)")
    ap.add_argument("--hashed-assets", action="store_true")
    ap.add_argument("--multi-tenant", action="store_true")
    ap.add_argument("--require-tenant", action="store_true")
    ap.add_argument("--scheduler", action="store_true")
    ap.add_argument("--allow-test-authenticator", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--node", default=None,
                    help="context: emit only this node + direct dependencies")
    ap.add_argument("--budget", type=int, default=None,
                    help="context: cap output at this many characters; "
                         "omissions are named with their fetch command")
    ap.add_argument("--json", action="store_true",
                    help="context/alive: machine-readable output for agents")
    ap.add_argument("--propose", action="store_true",
                    help="alive: include deterministic adaptation "
                         "proposals (never auto-applied)")
    ap.add_argument("--skip-benchmark", action="store_true")
    ap.add_argument("--test-count", type=int, default=None)
    ap.add_argument("--write", "-w", action="store_true")
    ap.add_argument("--rename", action="append", default=[],
                    help="migrate-sql rename hint Entity.old->new")
    ap.add_argument("--default", action="append", default=[],
                    help="migrate-sql default Entity.field=value")
    ap.add_argument("--python", default="3.12",
                    help="docker base python version")
    ap.add_argument("extra", nargs="*", default=[])
    args = ap.parse_args(argv)

    if args.command == "quality":
        from .quality import main as quality_main
        qargv = []
        if args.out:
            qargv += ["--out", args.out]
        if args.strict:
            qargv.append("--strict")
        if args.skip_benchmark:
            qargv.append("--skip-benchmark")
        return quality_main(qargv)
    if args.command == "release":
        from .release import build_release
        from . import __version__
        result = build_release(args.file or __version__,
                               args.out or "release",
                               test_count=args.test_count)
        print(json.dumps(result, indent=2, default=str))
        return 0
    if args.command == "release-verify":
        if not args.file:
            ap.error("release-verify needs a tarball")
        from .release import verify_bundle
        result = verify_bundle(args.file)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ok") else 1
    if args.command == "benchmark-guard":
        from .release import (capture_baselines, compare,
                              load_baselines, write_baselines)
        if args.update:
            print(json.dumps(write_baselines(), indent=2, default=str))
            return 0
        result = compare(capture_baselines("examples"),
                         load_baselines())
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ok") else 1
    if args.command == "skins-gallery":
        from .skins_gallery import write_gallery
        out = args.out or "skins.html"
        print(json.dumps(write_gallery(out), indent=2, default=str))
        return 0
    if args.command == "browser-verify":
        from .browser_verify import run as bv_run, format_report
        result = bv_run()
        print(format_report(result))
        return 0 if result["passed"] else 1
    if args.command == "sbom":
        if not args.file:
            ap.error("sbom needs a build directory")
        from .hardening import write_sbom
        out = args.out or "sbom.spdx.json"
        print(json.dumps(write_sbom(args.file, out,
                                     registry_dir=args.registry),
                         indent=2, default=str))
        return 0
    if args.command == "verify-reproducible":
        if not args.file:
            ap.error("verify-reproducible needs a .whole file")
        from .hardening import verify_reproducible
        with open(args.file, encoding="utf-8") as f:
            result = verify_reproducible(f.read())
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("reproducible") else 1
    if args.command == "scan-secrets":
        from .hardening import scan_for_secrets
        result = scan_for_secrets(args.file or ".")
        print(json.dumps(result, indent=2, default=str))
        return 0 if not result.get("findings") else 1
    if args.command == "lsp":
        from .lsp import main as lsp_main
        return lsp_main(["--registry", args.registry]
                        if args.registry else [])
    if args.command == "perf":
        from .perf import main as perf_main
        return perf_main(([args.file] if args.file else [])
                         + list(args.extra))
    if args.command == "fmt":
        from .formatter import main as fmt_main
        fmt_argv = ([args.file] if args.file else []) \
            + (["--check"] if args.check else []) \
            + (["--write"] if args.write else [])
        return fmt_main(fmt_argv)
    if args.command == "diff":
        if not args.file or not args.extra:
            ap.error("diff needs <old.whole> <new.whole>")
        from .evolution import diff_sources, build_migration, EvolutionError
        with open(args.file, encoding="utf-8") as f:
            old_src = f.read()
        with open(args.extra[0], encoding="utf-8") as f:
            new_src = f.read()
        try:
            diff = diff_sources(old_src, new_src)
            migration = build_migration(old_src, new_src)
            print(json.dumps({"diff": diff, "migration_plan": migration.plan},
                             indent=2, default=str))
            return 0
        except EvolutionError as e:
            print(json.dumps(e.diagnostics, indent=2, default=str))
            return 1
    if args.command == "resolve":
        reqs = ([args.file] if args.file else []) + list(args.extra)
        if not reqs:
            ap.error("resolve needs at least one name[@range]")
        from .evolution import resolution_report
        report = resolution_report(reqs, registry_dir=args.registry or "registry")
        print(json.dumps(report, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if args.command == "demo":
        from .demo import serve_demo
        port = args.port if args.port != 8765 else 8768
        print(f"Whole demo at http://{args.host}:{port} "
              "(Ctrl+C to stop)", file=sys.stderr)
        try:
            serve_demo(host=args.host, port=port, root=args.file or ".")
        except KeyboardInterrupt:
            pass
        return 0
    if args.command in ("systems-check", "systems-eject"):
        from .systems import validate_systems, eject_systems, SystemsError
        if not args.file:
            ap.error(f"{args.command} needs a .whole file")
        graph = _load(args.file, args.registry)
        diags = check(graph) + validate_systems(graph)
        if args.command == "systems-check" or errors(diags):
            print(json.dumps(diags, indent=2, default=str))
            return 1 if errors(diags) else 0
        try:
            result = eject_systems(graph, args.out or "dist-systems")
        except SystemsError as exc:
            print(json.dumps(exc.diagnostics, indent=2, default=str))
            return 1
        print(json.dumps(result, indent=2, default=str))
        return 0
    if args.command == "benchmark-pilot":
        from .benchmark_pilot import main as pilot_main
        pargv = ([args.file] if args.file else []) + list(args.extra)
        if args.out:
            pargv += ["--out", args.out]
        return pilot_main(pargv)
    if args.command in ("eject-ts", "migrate-sql", "docker"):
        from .interop_rc4 import (eject_typescript_server, sql_migration,
                                  docker_files, write_generated,
                                  InteropRc4Error)
        if not args.file:
            ap.error(f"{args.command} needs a .whole file")
        try:
            if args.command == "eject-ts":
                graph = _load(args.file, args.registry)
                files = eject_typescript_server(
                    graph, port=args.port if args.port != 8765 else 8787)
                written = write_generated(
                    files, args.out or "dist/ts-server")
                print(json.dumps({"written": written,
                                  "note": "skeleton: auth/consent/effects "
                                          "marked STUB in source"},
                                 indent=2, default=str))
                return 0
            if args.command == "docker":
                graph = _load(args.file, args.registry)
                files = docker_files(
                    graph, source_file=args.file, port=args.port,
                    python_version=args.python)
                written = write_generated(files, args.out or ".")
                print(json.dumps({"written": written,
                                  "note": "image not built; add auth "
                                          "flags before exposing"},
                                 indent=2, default=str))
                return 0
            if not args.extra:
                ap.error("migrate-sql needs <old.whole> <new.whole>")
            defaults = {}
            for item in args.default:
                key, _, raw = item.partition("=")
                if not key or not raw:
                    ap.error(f"--default needs Entity.field=value, "
                             f"got {item!r}")
                try:
                    defaults[key] = json.loads(raw)
                except ValueError:
                    defaults[key] = raw
            with open(args.file, encoding="utf-8") as f:
                old_src = f.read()
            with open(args.extra[0], encoding="utf-8") as f:
                new_src = f.read()
            rename_hints = {}
            for item in args.rename:
                entity, _, pair = item.partition(".")
                old_name, _, new_name = pair.partition("->")
                if not entity or not old_name or not new_name:
                    ap.error("--rename needs Entity.old->new, "
                             f"got {item!r}")
                rename_hints.setdefault(entity, {})[old_name] = new_name
            files = sql_migration(old_src, new_src,
                                  rename_hints=rename_hints or None,
                                  defaults=defaults or None)
            written = write_generated(files,
                                      args.out or "dist/migration")
            print(json.dumps({"written": written}, indent=2,
                             default=str))
            return 0
        except InteropRc4Error as exc:
            print(json.dumps({"ok": False, "error": str(exc)},
                             indent=2))
            return 1
    if args.command in ("wasm-encode", "systems-runtime",
                        "systems-bootimage"):
        from .systems import validate_systems
        if not args.file:
            ap.error(f"{args.command} needs a .whole file")
        graph = _load(args.file, args.registry)
        diags = check(graph) + validate_systems(graph)
        if errors(diags):
            print(json.dumps(diags, indent=2, default=str))
            return 1
        if args.command == "wasm-encode":
            from .wasm_encode import encode_graph_operations
            data = encode_graph_operations(graph)
            out = args.out or "module.wasm"
            with open(out, "wb") as handle:
                handle.write(data)
            print(json.dumps({"out": out, "bytes": len(data),
                              "format": "wasm-binary"}))
            return 0
        if args.command == "systems-runtime":
            from .c_runtime import write_c_runtime, emit_rust_runtime
            out = args.out or "dist-systems"
            result = write_c_runtime(graph, out)
            rust_dir = os.path.join(out, "rust", "src")
            os.makedirs(rust_dir, exist_ok=True)
            with open(os.path.join(rust_dir, "runtime.rs"), "w",
                      encoding="utf-8") as handle:
                handle.write(emit_rust_runtime(graph))
            print(json.dumps({"out": out, "c_runtime": result,
                              "rust": "skeleton, shape-checked only "
                                      "(rustc may be absent)"},
                             indent=2, default=str))
            return 0
        from .bootimage import write_bootimage
        result = write_bootimage(graph, args.out or "dist-boot")
        print(json.dumps({"bootable": False,
                          "warning": "NOT a bootable kernel",
                          "result": result}, indent=2, default=str))
        return 0
    if args.command == "import-format":
        from .interchange import import_format
        if not args.file or not args.extra:
            ap.error("import-format needs <format> <file>")
        with open(args.extra[0], encoding="utf-8") as handle:
            result = import_format(args.file, handle.read())
        for diag in result["diagnostics"]:
            print(json.dumps(diag), file=sys.stderr)
        if not result["source"]:
            return 1
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(result["source"])
            print(f"Imported {args.extra[0]} ({args.file}) -> {args.out}")
        else:
            print(result["source"])
        return 0
    if args.command == "export-format":
        from .interchange import export_format, InterchangeError
        if not args.file or not args.extra:
            ap.error("export-format needs <format> <file.whole>")
        graph = _load(args.extra[0], args.registry)
        try:
            exported = export_format(args.file, graph)
        except InterchangeError as exc:
            print(json.dumps([{"code": "IX000", "severity": "error",
                               "message": str(exc)}], indent=2))
            return 1
        text = exported if isinstance(exported, str) else json.dumps(exported, indent=2)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(text)
            print(f"Exported {args.extra[0]} ({args.file}) -> {args.out}")
        else:
            print(text)
        return 0
    if args.command == "adapter-check":
        from .interchange import adapter_to_whole
        if not args.file:
            ap.error("adapter-check needs an adapter JSON file")
        with open(args.file, encoding="utf-8") as handle:
            spec = json.load(handle)
        result = adapter_to_whole(spec)
        for diag in result["diagnostics"]:
            print(json.dumps(diag), file=sys.stderr)
        if not result["source"]:
            return 1
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(result["source"])
        else:
            print(result["source"])
        return 0
    if args.command == "resilience":
        from .resilience import main as resilience_main
        return resilience_main([args.file or "limits"])
    if args.command == "compat":
        from .compat import compatibility_report, migrate_graph
        if not args.file:
            ap.error("compat needs a graph JSON file")
        with open(args.file, encoding="utf-8") as handle:
            data = json.load(handle)
        report = compatibility_report(data)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                json.dump(migrate_graph(data), handle, indent=2)
            report["migrated_to"] = args.out
        print(json.dumps(report, indent=2, default=str))
        return 0 if report.get("compatible", True) else 1
    if args.command == "playground":
        from .playground import serve_playground
        port = args.port if args.port != 8765 else 8766
        print(f"Whole playground at http://{args.host}:{port} "
              "(Ctrl+C to stop)", file=sys.stderr)
        try:
            serve_playground(host=args.host, port=port)
        except KeyboardInterrupt:
            pass
        return 0
    if args.command == "docs":
        from .docs_site import build_docs
        out = args.out or "docs-site"
        written = build_docs(out, root=".")
        print(f"Built {len(written)} docs pages in {out}/ "
              f"(open {out}/index.html).")
        return 0
    if args.command == "repair-trial":
        from .repair_loop import main as repair_main
        repair_argv = []
        if args.out:
            repair_argv += ["--out-dir", args.out]
        return repair_main(repair_argv)
    if args.command == "mcp":
        from .mcp_server import serve_stdio
        serve_stdio()
        return 0
    if args.command == "benchmark":
        from .benchmark import main as benchmark_main
        bench_argv = [args.file or "examples"]
        if args.out:
            bench_argv += ["--out", args.out]
        return benchmark_main(bench_argv)
    if args.command == "model-benchmark":
        from .model_benchmark import main as mb_main
        mb_argv = [args.file or "briefs"]
        if args.command == "model-benchmark" and args.file == "score":
            ap.error("model-benchmark score needs an artifact: "
                     "use python3 -m whole.model_benchmark score <artifact> --brief <id>")
        if args.out:
            mb_argv += ["--out-dir", args.out]
        return mb_main(mb_argv)
    if args.command.startswith("registry-"):
        from .registry import (list_modules, verify_module, publish_local,
                               install, RegistryError)
        reg = args.registry or "registry"
        try:
            if args.command == "registry-list":
                print(json.dumps(list_modules(reg), indent=2, default=str))
                return 0
            if not args.file:
                ap.error(f"{args.command} needs a name/path")
            if args.command == "registry-verify":
                result = verify_module(args.file, reg)
                print(json.dumps(result, indent=2, default=str))
                return 0 if result.get("ok") else 1
            if args.command == "registry-publish":
                print(json.dumps(publish_local(args.file, reg), indent=2,
                                 default=str))
                return 0
            result = install(args.file, reg, args.out or "capabilities")
            print(f"Installed {args.file} to {result}")
            return 0
        except RegistryError as e:
            print(json.dumps(e.diagnostics, indent=2, default=str))
            return 1
    if args.command == "import":
        if not args.file:
            ap.error("import needs an OpenAPI JSON file")
        from .interop import import_openapi, OpenAPIImportError
        try:
            source = import_openapi(args.file)
        except (OpenAPIImportError, OSError) as e:
            print(json.dumps([{"code": "I001", "severity": "error",
                               "message": str(e)}], indent=2))
            return 1
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(source)
            print(f"Imported {args.file} -> {args.out}")
        else:
            print(source)
        return 0
    if not args.file:
        ap.error(f"{args.command} needs a .whole file")

    if args.command == "visual" and args.file.endswith((".html", ".htm")):
        from .visual import verify_file
        result = verify_file(args.file)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result["passed"] else 1
    try:
        graph = _load(args.file, args.registry)
    except Exception as e:
        # RegistryError carries structured diagnostics like ParseError.
        diags = getattr(e, "diagnostics", None)
        if diags is None and not isinstance(e, ParseError):
            raise
        print(json.dumps(diags or [e.diagnostic()], indent=2, default=str))
        return 1
    except OSError as e:
        print(json.dumps([{"code": "W000", "severity": "error",
                           "message": str(e)}], indent=2))
        return 1

    if args.command == "context":
        from .context import context_map, context_slice, context_json
        try:
            with open(args.file, encoding="utf-8") as f:
                source = f.read()
        except OSError:
            source = None
        try:
            if args.json:
                print(context_json(graph, name=args.node, source=source,
                                   budget=args.budget,
                                   file_label=args.file), end="")
            elif args.node:
                print(context_slice(graph, args.node, source=source,
                                    budget=args.budget,
                                    file_label=args.file), end="")
            else:
                print(context_map(graph, source=source,
                                  budget=args.budget,
                                  file_label=args.file), end="")
        except KeyError as e:
            print(json.dumps([{"code": "W000", "severity": "error",
                               "message": str(e)}], indent=2))
            return 1
        return 0

    if args.command == "alive":
        from .alive import alive_json, alive_report, proposals, render_alive
        if args.json:
            print(alive_json(graph, propose=args.propose), end="")
        else:
            print(render_alive(
                alive_report(graph),
                proposals(graph) if args.propose else None), end="")
        return 0

    if args.command == "graph":
        print(json.dumps(graph, indent=2))
        return 0

    diags = check(graph)
    if args.command == "check":
        print(json.dumps(diags, indent=2))
        errs = errors(diags)
        print(f"\n{len(errs)} error(s), {len(diags) - len(errs)} warning(s)",
              file=sys.stderr)
        return 1 if errs else 0

    if errors(diags):
        print(json.dumps(diags, indent=2))
        print("\nRefusing to build a fragment. Fix the scope first.",
              file=sys.stderr)
        return 1
    for d in diags:
        print(f"warning {d['code']} {d['node']}: {d['message']}",
              file=sys.stderr)

    if args.command == "simulate":
        results = simulate(graph)
        print(json.dumps(results, indent=2))
        return 0 if all(r["passed"] for r in results) else 1

    if args.command == "visual":
        from .visual import verify_visual
        result = verify_visual(graph, web_app(graph))
        print(json.dumps(result, indent=2, default=str))
        return 0 if result["passed"] else 1

    if args.command == "eject":
        from .interop import eject
        out = args.out or "ejected"
        result = eject(graph, out)
        print(f"Ejected {result['product']} to {out}/: "
              f"{len(result['files'])} files a human team can own.")
        return 0

    if args.command == "sync":
        if not (args.db_a and args.db_b):
            ap.error("sync needs --db-a and --db-b")
        from .sync import open_node, sync_nodes
        a = open_node(graph, args.db_a, node_id=args.node_a)
        b = open_node(graph, args.db_b, node_id=args.node_b)
        try:
            report = sync_nodes(a, b)
        finally:
            a.close(); b.close()
        print(json.dumps(report, indent=2, default=str))
        return 0 if report.get("converged") else 1

    if args.command == "native":
        from .native import generate_native
        out = args.out or "dist-native"
        result = generate_native(graph, out,
                                 external_assets=not args.single_file)
        from .native_assets import generate_native_assets
        assets = generate_native_assets(graph, out)
        print(f"Native package for {result['product']} in {out}/: "
              f"{len(result['files']) + len(assets.get('files', []))} files "
              f"(PWA generated; iOS/Android stubs + checklists; "
              f"desktop checklist/PWA-install).")
        if args.audit:
            from .native import audit_pwa, audit_operation_stubs
            from .native_assets import audit_desktop_scaffold
            audits = {"pwa": audit_pwa(out, graph),
                      "desktop": audit_desktop_scaffold(out, graph),
                      "stubs": audit_operation_stubs(graph, out)}
            print(json.dumps(audits, indent=2, default=str))
            return 0 if all(a.get("ok") for a in audits.values()) else 1
        return 0

    if args.command == "hosted":
        from .hosted import make_hosted_server
        from .security import load_key
        port = args.port if args.port != 8765 else 8767
        server = make_hosted_server(
            graph, db_path=args.db, host=args.host, port=port,
            auth_token=os.environ.get("WHOLE_HOSTED_TOKEN") or None,
            registry_dir=args.registry or (
                "registry" if os.path.isdir("registry") else None),
            require_auth=args.require_auth,
            signing_key=load_key())
        print(f"Whole hosted sync+registry at {server.url} "
              f"(db={args.db}, auth="
              f"{'bearer' if os.environ.get('WHOLE_HOSTED_TOKEN') else 'open-local'}, "
              "Ctrl+C to stop)", file=sys.stderr)
        try:
            server.start()
            import time as _time
            while True:
                _time.sleep(3600)
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()
        return 0

    if args.command == "serve":
        from .runtime import serve
        admin_token = os.environ.get(args.identity_admin_token_env) or None
        from .webauthn import legacy_mode_policy
        for _w in legacy_mode_policy(
                allow_test_authenticator=args.allow_test_authenticator,
                allow_body_tokens=args.allow_body_tokens)["warnings"]:
            print(f"WARNING: {_w}", file=sys.stderr)
        print(f"Serving {args.file} at http://{args.host}:{args.port} "
              f"(db={args.db}, require_auth={args.require_auth}, "
              f"require_identity={args.require_identity}"
              + (", identity admin endpoints DISABLED (no "
                 f"{args.identity_admin_token_env} env set; seeded DB only)"
                 if args.require_identity and not admin_token else "")
              + "). Ctrl+C to stop.", file=sys.stderr)
        try:
            serve(graph, host=args.host, port=args.port, db_path=args.db,
                  require_auth=args.require_auth,
                  require_identity=args.require_identity,
                  identity_admin_token=admin_token,
                  allow_token_endpoint=not args.require_identity,
                  read_override_roles=args.read_override_role,
                  write_override_roles=args.write_override_role,
                  allow_body_tokens=args.allow_body_tokens,
                  multi_tenant=args.multi_tenant,
                  require_tenant=args.require_tenant,
                  scheduler=args.scheduler)
        except KeyboardInterrupt:
            pass
        return 0

    out = args.out or "dist"
    from .assets import write_external_build
    summary = write_external_build(
        graph, out, single_file=args.single_file,
        hashed=args.hashed_assets)
    for warning in summary.get("warnings", []):
        print(f"warning: {warning}", file=sys.stderr)
    budget = summary.get("budget", {})
    print(f"Built {out}/ ({', '.join(summary['files'])}) "
          f"from {len(graph['nodes'])} graph nodes; "
          f"{budget.get('total_bytes', 0)} bytes "
          f"({budget.get('total_gzip_bytes', 0)} gzip), "
          f"mode={summary.get('mode')}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
