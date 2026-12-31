"""Whole Native assets (v0.5 lane): toolchain probe, PNG icons, store
listing assets and desktop wrapper scaffolds, from the same graph.

Honest scope, same contract as whole/native.py: everything here is
generated locally with the Python standard library only. Nothing is
downloaded, installed, compiled, signed, submitted or published.

- ``probe_toolchains`` reports which platform toolchains are actually
  on PATH (node/npm, java, gradle, swift, dotnet, cargo, electron,
  tauri, plus rustc/xcodebuild/adb) with versions, and
  ``assess_platforms`` turns that into a per-platform statement of the
  furthest artifact reachable *here*, naming the blockers. A missing
  toolchain is reported as missing, never papered over.
- ``generate_icon_set`` renders a real PNG icon set (48..1024, plus
  maskable variants) with a stdlib zlib/struct PNG encoder, branded
  from the graph's design tokens (background/accent/ink) and the
  product initial. This closes native.py's "SVG icon only" gap.
- ``generate_store_assets`` derives store listing metadata, a
  screenshot specification, a privacy / data-safety declaration draft
  and release notes from the graph. The privacy declaration is a
  *draft for human review*: the graph does not declare sharing,
  encryption or deletion behaviour, so those are surfaced as open
  questions instead of asserted.
- ``generate_desktop_scaffold`` writes Electron-shaped and
  Tauri-shaped wrapper config/source. It is a scaffold, clearly
  labelled: no wrapper binary is built and no dependency is fetched.
  Building one needs the matching toolchain (see the probe) and a
  dependency install the human chooses to run.
- ``generate_native_assets`` runs all of the above into one output
  directory and writes ``native-assets-manifest.json``.

Integration: call ``generate_native_assets(graph, out)`` after
``generate_native`` on the same ``out`` dir (the CLI order). Icons
land in ``icons/``, store assets in ``store/``, wrappers in
``desktop/``; when ``pwa/manifest.webmanifest`` already exists, the
192/512/maskable PNGs are also written into ``pwa/``, merged into
the manifest icon list and added to the service-worker precache, so
the hosted ``pwa/`` directory alone is installable.
``audit_desktop_scaffold(out, graph)`` verifies the wrappers.
"""
import json
import math
import os
import platform
import re
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

from .parser import by_kind

__all__ = [
    "ICON_SIZES", "MASKABLE_SIZES", "TOOL_SPECS",
    "probe_toolchains", "assess_platforms",
    "encode_png", "render_icon_png", "verify_png", "generate_icon_set",
    "derive_store_listing", "screenshot_spec", "privacy_declaration",
    "generate_store_assets", "generate_desktop_scaffold",
    "generate_native_assets", "audit_desktop_scaffold",
]

# ---------------------------------------------------------------- helpers

_DEFAULT_TOKENS = {"background": "#EEE2B2", "ink": "#111212",
                   "accent": "#F5C518"}
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def _product_node(graph):
    products = by_kind(graph, "product")
    return products[0] if products else None


def _product_name(graph):
    node = _product_node(graph)
    return str(node["name"]) if node else "WholeApp"


def _product_field(graph, key, default=""):
    node = _product_node(graph)
    if not node:
        return default
    value = node["fields"].get(key, default)
    return value if isinstance(value, str) else default


def _targets(graph):
    node = _product_node(graph)
    return _as_list(node["fields"].get("targets")) if node else []


def _slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    return slug or "wholeapp"


def _display_name(name):
    """ClinicDesk -> 'Clinic Desk'; Barbershop stays 'Barbershop'."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))
    spaced = re.sub(r"[_-]+", " ", spaced).strip()
    words = spaced.split(" ")
    words = [w if i == 0 or w.lower() not in ("and", "or", "the", "of")
             else w.lower() for i, w in enumerate(words)]
    return " ".join(words) or str(name)


def _tokens(graph):
    designs = by_kind(graph, "design")
    fields = designs[0]["fields"] if designs else {}
    tokens = {}
    for key, default in _DEFAULT_TOKENS.items():
        raw = fields.get(key) or (fields.get("bg")
                                  if key == "background" else None)
        raw = str(raw).strip() if raw else ""
        tokens[key] = raw if _COLOR_RE.match(raw) else default
    return tokens


_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_BUNDLE_ID_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z][A-Za-z0-9-]*)+$")


def _product_version(graph):
    """Graph-declared product version (semver), else 0.1.0.

    Every scaffold config (Electron package.json, Tauri conf,
    Cargo.toml, Tauri package.json) takes this one value, so the
    wrappers can never drift apart; audit_desktop_scaffold verifies.
    """
    raw = _product_field(graph, "version").strip()
    return raw if _SEMVER_RE.match(raw) else "0.1.0"


def _bundle_id(graph):
    """Graph-declared bundle/app id, else an honest placeholder.

    A product may declare ``bundle_id: "com.acme.shop"`` (also
    ``app_id``/``identifier``). Without one the scaffold keeps
    ``com.example.<slug>`` and the audit warns: a placeholder id
    must never reach a store.
    """
    for key in ("bundle_id", "app_id", "identifier"):
        raw = _product_field(graph, key).strip()
        if raw and _BUNDLE_ID_RE.match(raw):
            return raw
    slug = _slug(_product_name(graph)).replace("-", "")
    return f"com.example.{slug}"


def _write(root, relative, content):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
    return relative


def _json_text(data):
    return json.dumps(data, indent=2, sort_keys=False) + "\n"


def _truncate(text, limit):
    """Word-boundary truncation; returns (text, was_truncated)."""
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) <= limit:
        return text, False
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:.")
    return (cut or text[:limit]), True

# ------------------------------------------------------- toolchain probe

# name -> version argv (run against the resolved path, never a shell).
TOOL_SPECS = {
    "node": ["--version"],
    "npm": ["--version"],
    "java": ["-version"],          # prints to stderr on most JDKs
    "gradle": ["--version"],
    "swift": ["--version"],
    "dotnet": ["--version"],
    "cargo": ["--version"],
    "rustc": ["--version"],
    "electron": ["--version"],
    "tauri": ["--version"],
    "xcodebuild": ["-version"],
    "adb": ["version"],
}
_VERSION_RE = re.compile(r"\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.-]+)?")


def _default_runner(argv, timeout):
    proc = subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout, check=False)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _probe_one(name, version_args, which, runner, timeout):
    entry = {"present": False, "path": None, "version": None,
             "version_line": None, "source": None, "error": None}
    path = which(name)
    if not path:
        return entry
    entry.update(present=True, path=str(path), source="PATH")
    try:
        _code, stdout, stderr = runner([str(path)] + version_args, timeout)
    except subprocess.TimeoutExpired:
        entry["error"] = f"version command timed out after {timeout}s"
        return entry
    except OSError as exc:  # present but not executable, etc.
        entry["error"] = f"version command failed: {exc}"
        return entry
    for stream in (stdout, stderr):
        for line in str(stream).splitlines():
            line = line.strip()
            if line:
                entry["version_line"] = line
                match = _VERSION_RE.search(line)
                entry["version"] = match.group(0) if match else None
                return entry
    entry["error"] = "version command produced no output"
    return entry


def _probe_project_packages(project_dir):
    """electron/tauri declared or installed inside a project directory.

    PATH alone misses the normal case (project-local devDependencies),
    so when a project dir is given we also look at node_modules/.bin
    and package.json. A package.json entry is *declared*, not proof
    the binary runs; the entry says so via source="package.json".
    """
    found = {}
    root = Path(project_dir)
    for name in ("electron", "tauri"):
        for candidate in (root / "node_modules" / ".bin" / name,
                          root / "node_modules" / ".bin" / (name + ".cmd")):
            if candidate.is_file():
                found[name] = {"present": True, "path": str(candidate),
                               "version": None, "version_line": None,
                               "source": "project node_modules/.bin",
                               "error": None}
                break
    manifest = root / "package.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        deps = {}
        for section in ("dependencies", "devDependencies"):
            if isinstance(data.get(section), dict):
                deps.update(data[section])
        for name, package in (("electron", "electron"),
                              ("tauri", "@tauri-apps/cli")):
            if name not in found and package in deps:
                found[name] = {
                    "present": True, "path": str(manifest),
                    "version": str(deps[package]), "version_line": None,
                    "source": "package.json (declared, not verified "
                              "installed)", "error": None}
    return found


def probe_toolchains(timeout=5.0, which=None, runner=None,
                     project_dir=None, environ=None, system=None):
    """Probe platform toolchains; returns a structured report dict.

    ``which``/``runner``/``environ``/``system`` are injectable for
    tests; defaults use shutil.which, subprocess (argv only, no
    shell, ``timeout`` seconds per tool), os.environ and the real OS.
    Nothing is installed or downloaded; a tool that is absent is
    reported absent.
    """
    which = which or shutil.which
    runner = runner or _default_runner
    environ = os.environ if environ is None else environ
    tools = {name: _probe_one(name, args, which, runner, timeout)
             for name, args in TOOL_SPECS.items()}
    if project_dir:
        for name, entry in _probe_project_packages(project_dir).items():
            if not tools[name]["present"]:
                tools[name] = entry
    sdk_root = environ.get("ANDROID_HOME") or environ.get(
        "ANDROID_SDK_ROOT")
    return {
        "platform": {
            "system": system or platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "tools": tools,
        "android_sdk": {
            "env_var_set": bool(sdk_root),
            "path": sdk_root or None,
            "exists": bool(sdk_root) and Path(sdk_root).is_dir(),
        },
        "notes": [
            "Presence is PATH lookup"
            + (" plus the given project dir" if project_dir else "")
            + "; versions come from each tool's own version command.",
            "Presence of a toolchain is not a build: signing, store "
            "accounts, fees and review remain separate gates.",
        ],
    }


def _present(probe, name):
    return bool(probe.get("tools", {}).get(name, {}).get("present"))


def assess_platforms(probe, targets=None):
    """Furthest honest artifact per platform, given a probe report.

    Pure function of the probe dict, so it is testable with fabricated
    toolchains. ``level`` is one of: assets (generated files only),
    scaffold (wrapper/project shape, unbuilt), buildable (a local
    unsigned/simulator build is plausible with what is installed),
    never "signed" or "submitted" -- those are always account-gated.
    """
    system = probe.get("platform", {}).get("system", "")
    sdk = probe.get("android_sdk", {}).get("exists", False)
    out = {}

    out["pwa"] = {
        "level": "assets",
        "furthest_artifact": "installable PWA + PNG icon set + store "
                             "listing assets (generated here)",
        "blockers": ["needs HTTPS hosting for install prompts"],
        "account_gated": False,
    }

    ios_blockers = []
    if system != "Darwin":
        ios_blockers.append(f"host is {system or 'unknown'}, iOS builds "
                            "need macOS")
    if not _present(probe, "xcodebuild"):
        ios_blockers.append("xcodebuild not found (Xcode not installed)")
    if not _present(probe, "swift"):
        ios_blockers.append("swift not found")
    out["ios"] = {
        "level": "buildable" if not ios_blockers else "assets",
        "furthest_artifact": (
            "unsigned simulator build plausible; device/App Store "
            "builds still need signing" if not ios_blockers else
            "AppIntents stubs + icons + listing assets + checklist"),
        "blockers": ios_blockers,
        "account_gated": True,
        "account_note": "Apple Developer Program (annual fee), "
                        "signing/provisioning and App Review",
    }

    android_blockers = []
    if not _present(probe, "java"):
        android_blockers.append("java (JDK) not found")
    if not _present(probe, "gradle"):
        android_blockers.append("gradle not found (a Gradle wrapper "
                                "in a real project would also serve)")
    if not sdk:
        android_blockers.append("no Android SDK (ANDROID_HOME / "
                                "ANDROID_SDK_ROOT unset or missing)")
    out["android"] = {
        "level": "buildable" if not android_blockers else "assets",
        "furthest_artifact": (
            "unsigned debug APK/AAB plausible from a real Gradle "
            "project" if not android_blockers else
            "AppFunctions stubs + icons + listing assets + checklist"),
        "blockers": android_blockers,
        "account_gated": True,
        "account_note": "Google Play Console account (one-time fee), "
                        "upload keystore, Data safety form and review",
    }

    electron = _present(probe, "electron") and _present(probe, "node")
    tauri = _present(probe, "tauri") and _present(probe, "cargo")
    if electron or tauri:
        desktop_level, desktop_artifact = "buildable", (
            "local unsigned desktop package plausible via "
            + ("Electron" if electron else "Tauri")
            + " once dependencies are installed by the human")
        desktop_blockers = ["wrapper dependencies not installed here; "
                            "nothing was downloaded"]
    else:
        desktop_level, desktop_artifact = "scaffold", (
            "Electron/Tauri wrapper scaffold + PWA-install path; no "
            "desktop binary")
        desktop_blockers = []
        if not _present(probe, "electron"):
            desktop_blockers.append("electron not found")
        if not _present(probe, "tauri"):
            desktop_blockers.append("tauri CLI not found")
        if not _present(probe, "cargo"):
            desktop_blockers.append("cargo (Rust) not found, Tauri "
                                    "cannot build without it")
        if not _present(probe, "node"):
            desktop_blockers.append("node not found, Electron cannot "
                                    "build without it")
    for key, note in (
            ("windows", "Microsoft Partner Center account + fee for "
                        "the Store; code-signing certificate for "
                        "sideloaded installers (SmartScreen)"),
            ("macos", "Apple Developer account for Developer ID "
                      "signing + notarization, or Mac App Store review"),
            ("linux", "Flathub/Snap review for those stores; GPG "
                      "signing for self-hosted .deb/.rpm repos")):
        out[key] = {
            "level": desktop_level,
            "furthest_artifact": desktop_artifact,
            "blockers": list(desktop_blockers),
            "account_gated": True,
            "account_note": note,
        }
    if targets:
        out = {k: v for k, v in out.items()
               if k == "pwa" or k in targets}
    return out

# ------------------------------------------------------------- PNG icons

ICON_SIZES = (48, 72, 96, 128, 144, 152, 167, 180, 192, 256, 384,
              512, 1024)
MASKABLE_SIZES = (192, 512, 1024)

# 5x7 bitmap glyphs for the product initial ('#' = ink). Deliberately
# geometric: crisp at every icon size, no font file needed.
_GLYPHS = {
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".####", "#....", "#....", "#....", "#....", "#....", ".####"),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".####", "#....", "#....", "#.###", "#...#", "#...#", ".###."),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "#####"),
    "J": ("..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", ".#.#.", "..#..", "..#..", "..#..", ".#.#.", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "0": (".###.", "#..##", "#.#.#", "##..#", "#...#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", "#####"),
    "2": (".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": ("####.", "....#", "....#", ".###.", "....#", "....#", "####."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": (".###.", "#....", "#....", "####.", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", "..#..", "..#..", "..#.."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."),
}


def _hex_rgba(value, default=(0, 0, 0, 255)):
    text = str(value).strip().lstrip("#")
    try:
        if len(text) == 3:
            text = "".join(c * 2 for c in text)
        if len(text) == 6:
            text += "FF"
        if len(text) != 8:
            return default
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4, 6))
    except ValueError:
        return default


def encode_png(width, height, rows):
    """Encode RGBA rows (list of bytes, width*4 each) as PNG bytes.

    Stdlib only: zlib for IDAT, struct + zlib.crc32 for chunks.
    Filter type 0 on every scanline; 8-bit RGBA (colour type 6).
    """
    if width <= 0 or height <= 0 or len(rows) != height:
        raise ValueError("rows must match height")
    raw = b"".join(b"\x00" + row for row in rows)
    if any(len(row) != width * 4 for row in rows):
        raise ValueError("each row must be width*4 bytes")

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def verify_png(data):
    """Re-parse PNG bytes: signature, chunk CRCs, IHDR, IDAT pixels.

    Returns {valid, width, height, bit_depth, color_type, chunks,
    error}. Independent of the encoder's internals beyond the PNG
    format itself, so tests can trust it as a check.
    """
    result = {"valid": False, "width": None, "height": None,
              "bit_depth": None, "color_type": None, "chunks": [],
              "error": None}
    try:
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("bad PNG signature")
        pos, idat = 8, b""
        while pos < len(data):
            if pos + 12 > len(data):
                raise ValueError("truncated chunk")
            (length,) = struct.unpack(">I", data[pos:pos + 4])
            tag = data[pos + 4:pos + 8]
            body = data[pos + 8:pos + 8 + length]
            (crc,) = struct.unpack(
                ">I", data[pos + 8 + length:pos + 12 + length])
            if len(body) != length or \
                    zlib.crc32(tag + body) & 0xFFFFFFFF != crc:
                raise ValueError(f"CRC/length mismatch in {tag!r}")
            result["chunks"].append(tag.decode("ascii", "replace"))
            if tag == b"IHDR":
                (result["width"], result["height"], result["bit_depth"],
                 result["color_type"]) = struct.unpack(
                     ">IIBB", body[:10])
            elif tag == b"IDAT":
                idat += body
            pos += 12 + length
        if result["width"] is None or not idat:
            raise ValueError("missing IHDR or IDAT")
        raw = zlib.decompress(idat)
        bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[result["color_type"]]
        stride = 1 + result["width"] * bpp
        if len(raw) != stride * result["height"]:
            raise ValueError("IDAT pixel data size mismatch")
        result["valid"] = True
    except (ValueError, KeyError, struct.error, zlib.error) as exc:
        result["error"] = str(exc)
    return result


def render_icon_png(size, background="#EEE2B2", accent="#F5C518",
                    ink="#111212", initial="W", maskable=False):
    """Render the branded icon at ``size``x``size`` as PNG bytes.

    Design mirrors native.py's icon.svg: background ground, accent
    rounded square, ink product initial. Maskable variants keep all
    content inside the central safe zone (accent inset 20% instead
    of 11%) on a full-bleed background, per the maskable-icon spec.
    Opaque everywhere: iOS/Play icons must not rely on transparency.
    """
    size = int(size)
    if size < 8:
        raise ValueError("icon size must be at least 8")
    bg = bytes(_hex_rgba(background, (238, 226, 178, 255)))
    acc = bytes(_hex_rgba(accent, (245, 197, 24, 255)))
    ink_b = bytes(_hex_rgba(ink, (17, 18, 18, 255)))
    glyph = _GLYPHS.get(str(initial).strip().upper()[:1], _GLYPHS["W"])

    inset = round(size * (0.20 if maskable else 0.11))
    radius = max(2, round(size * 0.16))
    box = size - 2 * inset                     # accent square side
    letter_h = round(box * (0.52 if maskable else 0.58))
    letter_w = round(letter_h * 5 / 7)
    lx = (size - letter_w) // 2
    ly = (size - letter_h) // 2

    rows = []
    for y in range(size):
        segments = [(0, size, bg)]
        if inset <= y < size - inset:
            # Rounded-corner horizontal inset for this scanline.
            dy = min(y - inset, size - inset - 1 - y)
            if dy < radius:
                dx = radius - math.sqrt(max(
                    0.0, radius * radius - (radius - dy - 0.5) ** 2))
                x0 = inset + int(math.ceil(dx))
            else:
                x0 = inset
            segments.append((x0, size - x0, acc))
        if ly <= y < ly + letter_h:
            glyph_row = glyph[min(6, (y - ly) * 7 // letter_h)]
            for col, cell in enumerate(glyph_row):
                if cell == "#":
                    cx0 = lx + col * letter_w // 5
                    cx1 = lx + (col + 1) * letter_w // 5
                    segments.append((cx0, max(cx1, cx0 + 1), ink_b))
        # Paint segments in order over the background run.
        row = bytearray(bg * size)
        for x0, x1, colour in segments[1:]:
            x0, x1 = max(0, x0), min(size, x1)
            if x1 > x0:
                row[x0 * 4:x1 * 4] = colour * (x1 - x0)
        rows.append(bytes(row))
    return encode_png(size, size, rows)


def generate_icon_set(graph, out_dir):
    """Write icons/icon-<size>.png + maskable variants + icons.json.

    Returns {files, product, initial, tokens, sizes, maskable_sizes,
    manifest_icons}; manifest_icons entries merge directly into a
    PWA webmanifest ``icons`` list (paths relative to out_dir).
    """
    product = _product_name(graph)
    tokens = _tokens(graph)
    initial = (product.strip()[:1] or "W").upper()
    files, manifest_icons = [], []
    for size in ICON_SIZES:
        rel = f"icons/icon-{size}.png"
        _write(out_dir, rel, render_icon_png(
            size, tokens["background"], tokens["accent"],
            tokens["ink"], initial))
        files.append(rel)
        manifest_icons.append({"src": rel, "sizes": f"{size}x{size}",
                               "type": "image/png", "purpose": "any"})
    for size in MASKABLE_SIZES:
        rel = f"icons/icon-maskable-{size}.png"
        _write(out_dir, rel, render_icon_png(
            size, tokens["background"], tokens["accent"],
            tokens["ink"], initial, maskable=True))
        files.append(rel)
        manifest_icons.append({"src": rel, "sizes": f"{size}x{size}",
                               "type": "image/png",
                               "purpose": "maskable"})
    index = {
        "product": product, "initial": initial, "tokens": tokens,
        "sizes": list(ICON_SIZES),
        "maskable_sizes": list(MASKABLE_SIZES),
        "manifest_icons": manifest_icons,
        "notes": [
            "Opaque PNGs (iOS/Play requirement); maskable variants "
            "keep content in the central safe zone.",
            "Store picks: App Store 1024, Google Play 512, PWA "
            "192+512 (any) and 512 maskable, Windows/macOS/Linux "
            "desktop 256/512/1024.",
            "Generated mark from design tokens; replace with final "
            "brand artwork before submission if the brand has one.",
        ],
    }
    files.append(_write(out_dir, "icons/icons.json", _json_text(index)))
    return {"files": files, "product": product, "initial": initial,
            "tokens": tokens, "sizes": list(ICON_SIZES),
            "maskable_sizes": list(MASKABLE_SIZES),
            "manifest_icons": manifest_icons}

# ---------------------------------------------------------- store assets

# Category guess rules, checked in order; first rule with a keyword
# hit wins and the match is recorded, so the guess is auditable and
# overridable -- never presented as a store decision.
_CATEGORY_RULES = [
    (("patient", "clinic", "doctor", "medical", "health", "dental",
      "pharmacy", "appointment"),
     {"label": "Medical", "app_store": "Medical",
      "google_play": "Medical", "microsoft_store": "Health & fitness"}),
    (("student", "school", "course", "learn", "lesson", "teacher",
      "classroom"),
     {"label": "Education", "app_store": "Education",
      "google_play": "Education", "microsoft_store": "Education"}),
    (("restaurant", "food", "menu", "recipe", "kitchen", "cafe"),
     {"label": "Food & Drink", "app_store": "Food & Drink",
      "google_play": "Food & Drink",
      "microsoft_store": "Food & dining"}),
    (("travel", "flight", "hotel", "trip", "tour"),
     {"label": "Travel", "app_store": "Travel",
      "google_play": "Travel & Local",
      "microsoft_store": "Travel"}),
    # Lifestyle before Business: a barbershop is a booking/lifestyle
    # product even though "shop" also appears; inventory/stock
    # products match no lifestyle keyword and fall through.
    (("haircut", "barber", "salon", "booking", "book", "beauty",
      "fitness", "gym"),
     {"label": "Lifestyle", "app_store": "Lifestyle",
      "google_play": "Lifestyle", "microsoft_store": "Lifestyle"}),
    (("inventory", "stock", "warehouse", "invoice", "accounting",
      "sales", "shop", "store", "cashier", "order"),
     {"label": "Business", "app_store": "Business",
      "google_play": "Business", "microsoft_store": "Business"}),
    (("pay", "bank", "money", "wallet", "finance", "loan", "budget"),
     {"label": "Finance", "app_store": "Finance",
      "google_play": "Finance", "microsoft_store": "Personal finance"}),
]
_CATEGORY_FALLBACK = {"label": "Productivity",
                      "app_store": "Productivity",
                      "google_play": "Productivity",
                      "microsoft_store": "Productivity"}
_STOPWORDS = {
    "the", "and", "for", "with", "from", "one", "place", "online",
    "offline", "every", "your", "you", "are", "this", "that", "into",
    "over", "under", "their", "them", "then", "than", "when", "what",
    "will", "can", "all", "any", "per", "via", "its", "it", "in",
    "on", "of", "to", "a", "an", "or", "is", "at", "by", "be", "see",
}


def _graph_text(graph):
    parts = [_product_name(graph), _product_field(graph, "outcome")]
    for kind in ("entity", "operation", "journey", "actor"):
        parts += [str(n["name"]) for n in by_kind(graph, kind)]
    return " ".join(parts)


def _guess_category(graph):
    text = _graph_text(graph).lower()
    words = set(re.findall(r"[a-z]+", text))
    # CamelCase names contribute their parts too (BookHaircut).
    for node in graph["nodes"]:
        words.update(w.lower() for w in
                     re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z]+",
                                str(node["name"])))
    for keywords, category in _CATEGORY_RULES:
        matched = [k for k in keywords if k in words]
        if matched:
            return {**category, "matched_keywords": matched,
                    "method": "keyword rule over product/outcome/"
                              "entity/operation/journey/actor names; "
                              "first matching rule wins",
                    "confidence": "guess -- confirm before submission"}
    return {**_CATEGORY_FALLBACK, "matched_keywords": [],
            "method": "no keyword rule matched; fallback category",
            "confidence": "guess -- confirm before submission"}


def _keywords(graph, limit=12):
    seen, out = set(), []
    sources = [_product_field(graph, "outcome")]
    sources += [str(n["name"]) for n in by_kind(graph, "entity")]
    sources += [str(n["name"]) for n in by_kind(graph, "operation")]
    for source in sources:
        spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", source)
        for word in re.findall(r"[a-z][a-z0-9]+", spaced.lower()):
            if word not in _STOPWORDS and word not in seen \
                    and len(word) > 2:
                seen.add(word)
                out.append(word)
    return out[:limit]


def derive_store_listing(graph):
    """Store listing metadata derived from the graph (dict, no I/O).

    Short/full descriptions come from product.outcome plus the
    declared operations/journeys; per-store fields respect the
    stores' published character limits and flag truncation.
    """
    product = _product_name(graph)
    display = _display_name(product)
    outcome = _product_field(graph, "outcome").strip()
    operations = by_kind(graph, "operation")
    journeys = by_kind(graph, "journey")
    entities = by_kind(graph, "entity")
    non_goals = _as_list(_product_node(graph)["fields"].get("non_goals")
                         if _product_node(graph) else None)
    category = _guess_category(graph)
    keywords = _keywords(graph)

    short_source = outcome or f"{display}, built with Whole."
    short, short_truncated = _truncate(short_source, 80)
    subtitle, subtitle_truncated = _truncate(short_source, 30)

    lines = [outcome or short_source, ""]
    if operations:
        lines.append("What you can do:")
        for op in operations:
            effect = str(op["fields"].get("effect") or "").strip()
            lines.append(f"- {_display_name(op['name'])}"
                         + (f": {effect}" if effect else ""))
        lines.append("")
    if journeys:
        lines.append("Journeys: " + ", ".join(
            _display_name(j["name"]) for j in journeys) + ".")
    if entities:
        lines.append("Keeps track of: " + ", ".join(
            _display_name(e["name"]) for e in entities) + ".")
    if any(str(op["fields"].get("offline") or "").strip()
           for op in operations):
        lines.append("Works offline where the product declares it; "
                     "queued work reconciles on reconnect.")
    if non_goals:
        lines.append("Deliberately not: " + ", ".join(
            g.replace("_", " ") for g in non_goals) + ".")
    full = "\n".join(lines).strip() + "\n"
    promo, promo_truncated = _truncate(short_source, 170)
    ios_keywords, ios_kw_truncated = _truncate(",".join(keywords), 100)

    return {
        "product": product,
        "name": display,
        "short_description": short,
        "full_description": full,
        "category": category,
        "keywords": keywords,
        "targets": _targets(graph),
        "stores": {
            "app_store": {
                "name": _truncate(display, 30)[0],
                "subtitle": subtitle,
                "subtitle_truncated": subtitle_truncated,
                "promotional_text": promo,
                "promotional_text_truncated": promo_truncated,
                "description": full,
                "keywords": ios_keywords,
                "keywords_truncated": ios_kw_truncated,
                "primary_category": category["app_store"],
                "icon": "icons/icon-1024.png",
            },
            "google_play": {
                "title": _truncate(display, 30)[0],
                "short_description": short,
                "short_description_truncated": short_truncated,
                "full_description": full,
                "category": category["google_play"],
                "icon": "icons/icon-512.png",
                "feature_graphic": "1024x500 (spec only, see "
                                   "screenshots.json)",
            },
            "microsoft_store": {
                "name": display,
                "short_description": short,
                "description": full,
                "category": category["microsoft_store"],
                "icon": "icons/icon-256.png",
            },
        },
        "derivation": {
            "name": "product name, CamelCase spaced",
            "descriptions": "product.outcome, then declared "
                            "operations/journeys/entities/offline "
                            "behaviour/non-goals from the graph",
            "category": category["method"],
            "keywords": "outcome + entity/operation names, "
                        "stopwords removed, order preserved",
        },
        "human_must_supply": [
            "support URL and privacy policy URL (hosted, real)",
            "confirm category, age rating and content declarations",
            "review every description claim against the shipped app",
            "localisations, if any (none generated)",
        ],
    }


def screenshot_spec(graph):
    """Screenshot sizes per store + scenes derived from journeys.

    A specification, not screenshots: no app was run or captured.
    Scenes name what to capture (journey steps and the empty/error/
    offline branches the graph declares) with caption copy.
    """
    product = _product_name(graph)
    outcome = _product_field(graph, "outcome").strip()
    scenes = [{
        "id": "hero", "source": "product.outcome",
        "caption": _truncate(outcome or _display_name(product), 60)[0],
        "capture": "home/first surface in its best real state, real "
                   "data, no placeholder text",
    }]
    for journey in by_kind(graph, "journey"):
        name = str(journey["name"])
        steps = _as_list(journey["fields"].get("steps"))
        scenes.append({
            "id": f"{_slug(name)}-main", "source": f"journey:{name}",
            "caption": _display_name(name),
            "capture": "walk the journey steps and capture the "
                       "decisive screen: " + ", ".join(steps),
            "steps": steps,
        })
        for branch in ("empty", "error", "offline"):
            text = str(journey["fields"].get(branch) or "").strip()
            if text:
                scenes.append({
                    "id": f"{_slug(name)}-{branch}",
                    "source": f"journey:{name}.{branch}",
                    "caption": _truncate(text, 60)[0],
                    "capture": f"force the {branch} branch and capture "
                               f"exactly what the graph promises: {text}",
                })
    return {
        "product": product,
        "status": "spec only -- no screenshots were captured; capture "
                  "from the real running app at these sizes",
        "stores": {
            "app_store": {
                "iphone_6_7": {"size": "1290x2796", "required": True},
                "iphone_6_5": {"size": "1242x2688", "required": False},
                "ipad_12_9": {"size": "2048x2732",
                              "required": "only if iPad is supported"},
                "max_per_device": 10,
            },
            "google_play": {
                "phone": {"size": "1080x1920 or larger, 16:9 or 9:16",
                          "min_count": 2, "max_count": 8},
                "feature_graphic": {"size": "1024x500",
                                    "required": True},
                "tablet_7": {"size": "1200x1920", "required": False},
                "tablet_10": {"size": "1600x2560", "required": False},
            },
            "microsoft_store": {
                "desktop": {"size": "1366x768 or larger, 16:9",
                            "min_count": 1, "max_count": 10},
            },
        },
        "scenes": scenes,
        "rules": [
            "Real app, real data: no mockups that promise screens "
            "the graph does not declare.",
            "Captions come from the graph (outcome/journey copy); "
            "keep them truthful after any copy change.",
            "Check each store's current size/count rules at "
            "submission time; they change.",
        ],
    }


# field name/type -> (data category, apple label, play data-safety type)
_DATA_RULES = [
    (("email",), "contact info", "Email Address",
     "Personal info / Email address"),
    (("phone", "mobile", "whatsapp"), "contact info", "Phone Number",
     "Personal info / Phone number"),
    (("name", "customer", "patient", "user", "member"),
     "identifiers / user content", "Name",
     "Personal info / Name"),
    (("address", "location", "gps", "latitude", "longitude"),
     "location", "Precise Location", "Location / Approximate location"),
    (("price", "amount", "total", "balance", "payment", "card",
      "account_number"), "financial info", "Payment Info",
     "Financial info / Purchase history"),
    (("condition", "diagnosis", "health", "medical", "symptom",
      "treatment"), "health data", "Health",
     "Health and fitness / Health info"),
    (("password", "token", "secret"), "credentials",
     "Other Data Types", "Personal info / Other info"),
    (("photo", "image", "avatar", "file", "document"),
     "user content", "Photos or Videos",
     "Photos and videos / Photos"),
    (("date", "time", "slot", "day", "schedule"), "usage / scheduling",
     "Product Interaction", "App activity / Other actions"),
]


_PERSON_ENTITIES = ("patient", "customer", "user", "member",
                    "person", "client", "student", "employee")


def _classify_field(field, ftype, entity=""):
    # A bare "name" field is personal data only on a person-shaped
    # entity; Product.name is catalogue content, not an identifier.
    if str(field).lower() == "name" and not any(
            p in str(entity).lower() for p in _PERSON_ENTITIES):
        return ("user content", "Other Data Types",
                "App activity / Other user-generated content")
    haystack = f"{field} {ftype}".lower()
    if str(ftype).lower() in ("email", "phone", "money"):
        haystack += " " + {"email": "email", "phone": "phone",
                           "money": "price"}[str(ftype).lower()]
    for needles, category, apple, play in _DATA_RULES:
        if any(n in haystack for n in needles):
            return category, apple, play
    return ("user content", "Other Data Types",
            "App activity / Other user-generated content")


def privacy_declaration(graph):
    """Privacy / data-safety declaration draft derived from the graph.

    Derived from entity fields+types, entity privacy prose, policies,
    consent nodes and integrations. Sharing, encryption, retention
    and deletion are NOT in the graph, so they are open questions for
    a human -- this draft must not be submitted as-is.
    """
    entities = by_kind(graph, "entity")
    policies = by_kind(graph, "policy")
    consents = by_kind(graph, "consent")
    integrations = by_kind(graph, "integration")
    collected, by_category = [], {}
    for entity in entities:
        fields = _as_list(entity["fields"].get("fields"))
        types = entity.get("field_types") or {}
        privacy = str(entity["fields"].get("privacy") or "").strip()
        for field in fields:
            category, apple, play = _classify_field(
                field, types.get(field, ""), entity["name"])
            entry = {
                "entity": str(entity["name"]), "field": field,
                "type": types.get(field) or "untyped",
                "category": category,
                "app_store_label": apple,
                "google_play_data_safety": play,
                "visibility_declared": privacy or None,
                "purpose": "app functionality (declared operation "
                           "effects) -- confirm per field",
                "shared_with_third_parties": "UNKNOWN -- graph does "
                                             "not declare sharing",
                "optional_or_required": "confirm (field modifiers: "
                + (", ".join((entity.get("field_modifiers") or {})
                             .get(field, [])) or "none declared")
                + ")",
            }
            collected.append(entry)
            by_category.setdefault(category, []).append(
                f"{entity['name']}.{field}")
    return {
        "product": _product_name(graph),
        "status": "DRAFT for human review -- derived from the graph; "
                  "do not submit until every open question is answered",
        "data_collected": collected,
        "categories": {k: sorted(v) for k, v in sorted(
            by_category.items())},
        "entity_privacy": {
            str(e["name"]): str(e["fields"].get("privacy") or "")
            for e in entities},
        "policies": {str(p["name"]): str(p["fields"].get("rule") or "")
                     for p in policies},
        "consent": [{
            "name": str(c["name"]),
            "actor": str(c["fields"].get("actor") or ""),
            "operations": _as_list(c["fields"].get("operations")),
            "limits": str(c["fields"].get("limits") or ""),
        } for c in consents],
        "integrations": [{
            "name": str(i["name"]),
            "provider": str(i["fields"].get("provider") or ""),
            "purpose": str(i["fields"].get("purpose") or ""),
            "note": "third-party data sharing through this "
                    "integration must be declared if it sends user "
                    "data",
        } for i in integrations],
        "open_questions": [
            "Is any collected data shared with third parties "
            "(analytics, payments, messaging)? The graph does not say.",
            "Is data encrypted in transit and at rest in the shipped "
            "app/backend?",
            "Can users request deletion of their data, and how?",
            "Is account creation required, and what identifiers does "
            "it create?",
            "What is the retention period per entity?",
            "Hosted privacy policy URL (required by every store).",
        ],
        "derivation": "entity fields/types classified by documented "
                      "keyword rules; privacy prose, policies, "
                      "consent and integrations copied from the graph",
    }


def _release_notes(graph):
    product = _display_name(_product_name(graph))
    outcome = _product_field(graph, "outcome").strip()
    operations = by_kind(graph, "operation")
    journeys = by_kind(graph, "journey")
    lines = [
        f"# {product} -- release notes template",
        "",
        "Template generated from the graph. Replace the version/date,",
        "delete what did not ship, and never claim a fix or feature",
        "that is not in the build being submitted.",
        "",
        "## Version <x.y.z> (<yyyy-mm-dd>)",
        "",
        "### What's new",
        "",
        f"- {outcome}" if outcome else "- First release.",
    ]
    for op in operations:
        effect = str(op["fields"].get("effect") or "").strip()
        lines.append(f"- {_display_name(op['name'])}"
                     + (f": {effect}" if effect else ""))
    if journeys:
        lines += ["", "### Journeys in this release", ""]
        lines += [f"- {_display_name(j['name'])}" for j in journeys]
    lines += [
        "", "### Fixes", "",
        "- <user-visible fix, or delete this section>", "",
        "### Known issues", "",
        "- <honest known issue, or 'None known'>", "",
        "### Store short form (<=500 chars, edit before use)", "",
        _truncate(outcome or f"{product} update.", 500)[0], "",
    ]
    return "\n".join(lines)


def generate_store_assets(graph, out_dir):
    """Write store/{listing,screenshots,privacy}.json + release notes."""
    listing = derive_store_listing(graph)
    files = [
        _write(out_dir, "store/listing.json", _json_text(listing)),
        _write(out_dir, "store/screenshots.json",
               _json_text(screenshot_spec(graph))),
        _write(out_dir, "store/privacy.json",
               _json_text(privacy_declaration(graph))),
        _write(out_dir, "store/release-notes.md",
               _release_notes(graph)),
    ]
    return {"files": files, "listing": listing}


# ------------------------------------------------- PWA icon merge (rc3)

_PWA_ICONS = ((192, False), (512, False), (512, True))


def _merge_pwa_icons(graph, out_dir):
    """Merge generated PNG icons into an existing pwa/ (rc3 fix).

    ``generate_native`` emits only an SVG icon, which is not enough
    for Chrome installability (PNG 192 + 512 required). When this
    runs after it on the same directory (CLI order), write
    icon-192.png / icon-512.png / icon-maskable-512.png *inside*
    pwa/ -- the hosted unit -- merge them into
    manifest.webmanifest, and add them to the service-worker
    APP_SHELL precache. Returns a report dict; a missing or invalid
    manifest is reported, never silently rewritten from scratch.
    """
    root = Path(out_dir)
    manifest_path = root / "pwa" / "manifest.webmanifest"
    if not manifest_path.is_file():
        return {"merged": False,
                "reason": "no pwa/manifest.webmanifest yet; run "
                          "generate_native first (CLI order)"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"merged": False,
                "reason": f"pwa manifest unreadable, left untouched: {exc}"}
    product = _product_name(graph)
    tokens = _tokens(graph)
    initial = (product.strip()[:1] or "W").upper()
    files, entries = [], []
    for size, maskable in _PWA_ICONS:
        name = f"icon-maskable-{size}.png" if maskable \
            else f"icon-{size}.png"
        rel = f"pwa/{name}"
        _write(out_dir, rel, render_icon_png(
            size, tokens["background"], tokens["accent"],
            tokens["ink"], initial, maskable=maskable))
        files.append(rel)
        entries.append({"src": name, "sizes": f"{size}x{size}",
                        "type": "image/png",
                        "purpose": "maskable" if maskable else "any"})
    icons = [icon for icon in manifest.get("icons", [])
             if isinstance(icon, dict)
             and icon.get("src") not in {e["src"] for e in entries}]
    manifest["icons"] = icons + entries
    manifest_path.write_text(_json_text(manifest), encoding="utf-8",
                             newline="\n")
    precache_added = []
    sw_path = root / "pwa" / "sw.js"
    if sw_path.is_file():
        sw = sw_path.read_text(encoding="utf-8")
        for entry in entries:
            url = "./" + entry["src"]
            if f'"{url}"' not in sw:
                sw, count = re.subn(
                    r"(const APP_SHELL = \[\n)",
                    r"\g<1>" + f'  "{url}",\n', sw, count=1)
                if count:
                    precache_added.append(url)
        if precache_added:
            sw_path.write_text(sw, encoding="utf-8", newline="\n")
    return {"merged": True, "files": files, "icons": entries,
            "precache_added": precache_added,
            "manifest": "pwa/manifest.webmanifest"}


# ------------------------------------------------------- desktop scaffold

_SCAFFOLD_BANNER = (
    "SCAFFOLD ONLY: generated by Whole Native assets. No binary was "
    "built, no dependency was downloaded or installed, and nothing "
    "was signed. Pin dependency versions, install them yourself, "
    "wire the TODOs, then build with the platform toolchain.")


def _electron_files(graph, app_path):
    product = _product_name(graph)
    display = _display_name(product)
    tokens = _tokens(graph)
    package = {
        "name": _slug(product),
        "version": _product_version(graph),
        "description": _truncate(
            _product_field(graph, "outcome") or display, 120)[0],
        "main": "main.js",
        "private": True,
        "scripts": {
            "start": "electron .",
            "dist": "electron-builder",
        },
        "devDependencies": {
            "electron": "*",
            "electron-builder": "*",
        },
        "build": {
            "appId": _bundle_id(graph),
            "productName": display,
            "files": ["main.js", "preload.js"],
            # The whole generated PWA shell (index + css/js/manifest/
            # icons/offline), not just index.html: external-asset
            # builds break without their siblings. Packaged path is
            # process.resourcesPath/pwa (see main.js).
            "extraResources": [
                {"from": "../../pwa", "to": "pwa",
                 "filter": ["**/*"]},
            ],
            "win": {"target": "nsis",
                    "icon": "../../icons/icon-256.png"},
            "mac": {"target": "dmg",
                    "icon": "../../icons/icon-512.png",
                    "category": "public.app-category.productivity",
                    "hardenedRuntime": True,
                    "gatekeeperAssess": False,
                    "entitlements": "entitlements.mac.plist",
                    "entitlementsInherit": "entitlements.mac.plist"},
            "linux": {"target": "AppImage",
                      "icon": "../../icons/icon-512.png",
                      "category": "Office"},
        },
        "_whole_scaffold": _SCAFFOLD_BANNER + " Replace any "
        "com.example appId and the '*' dependency versions before "
        "any real build; signing/notarization are separate gates.",
    }
    main_js = f"""// {_SCAFFOLD_BANNER}
const {{ app, BrowserWindow, session, shell }} = require("electron");
const path = require("path");

// The generated PWA shell, or a hosted URL if WHOLE_APP_URL is set.
// Dev/scaffold: ../../pwa beside this wrapper. Packaged: the copy
// electron-builder puts in resources via build.extraResources.
const DEV_APP_PATH = path.join(__dirname, {json.dumps(app_path)});
const APP_PATH = app.isPackaged
  ? path.join(process.resourcesPath, "pwa", "index.html")
  : DEV_APP_PATH;
const APP_URL = process.env.WHOLE_APP_URL || "";

function createWindow() {{
  const win = new BrowserWindow({{
    width: 1200,
    height: 800,
    backgroundColor: {json.dumps(tokens["background"])},
    webPreferences: {{
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    }},
  }});
  // External links open in the system browser, never in-app, and
  // in-page navigation away from the shell is refused the same way.
  win.webContents.setWindowOpenHandler(({{ url }}) => {{
    shell.openExternal(url);
    return {{ action: "deny" }};
  }});
  win.webContents.on("will-navigate", (event, url) => {{
    if (!url.startsWith("file://") && !(APP_URL && url.startsWith(APP_URL))) {{
      event.preventDefault();
      shell.openExternal(url);
    }}
  }});
  if (APP_URL) {{
    win.loadURL(APP_URL);
  }} else {{
    win.loadFile(APP_PATH);
  }}
}}

app.whenReady().then(() => {{
  // Deny every web permission (camera, mic, geolocation, ...) by
  // default; grant one only when a graph operation truly needs it.
  session.defaultSession.setPermissionRequestHandler(
    (_webContents, _permission, callback) => callback(false));
  createWindow();
  app.on("activate", () => {{
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  }});
}});
app.on("window-all-closed", () => {{
  if (process.platform !== "darwin") app.quit();
}});
"""
    preload_js = f"""// {_SCAFFOLD_BANNER}
// Intentionally empty: the web app gets no Node/Electron surface.
// Expose a narrow, audited bridge here only if a real need appears:
// const {{ contextBridge }} = require("electron");
// contextBridge.exposeInMainWorld("wholeDesktop", {{ platform: process.platform }});
"""
    readme = f"""# {display} -- Electron wrapper (scaffold)

{_SCAFFOLD_BANNER}

## Shape

- `package.json` -- Electron + electron-builder shape; `*` versions
  must be pinned by a human before use.
- `main.js` -- one sandboxed window (contextIsolation on,
  nodeIntegration off) loading `{app_path}` (the generated PWA
  shell) or `$WHOLE_APP_URL`.
- `preload.js` -- empty on purpose; no bridge surface by default.
- `entitlements.mac.plist` -- hardened-runtime entitlements shape
  for macOS signing/notarization; review before use.
- `build.extraResources` copies the whole `../../pwa` shell into the
  packaged app (resources/pwa); `main.js` loads that copy when
  packaged and `../../pwa/index.html` when run from the scaffold.
- Web permissions are denied by default and external navigation is
  handed to the system browser.

## To make it real (human steps, none done here)

1. Install Node, pin `electron`/`electron-builder` versions, run
   `npm install` yourself (downloads happen then, not before).
2. Replace `com.example.*` appId with an identifier you own.
3. `npm start` to run; `npm run dist` to package per-OS.
4. Signing: Windows code-signing certificate (SmartScreen), macOS
   Developer ID + notarization, Linux GPG/store review. Store
   submission is a further account/review gate per platform.
"""
    entitlements = """<?xml version="1.0" encoding="UTF-8"?>
<!-- Scaffold entitlements for macOS hardened-runtime signing.
     Electron needs allow-jit / allow-unsigned-executable-memory;
     review every key before notarizing, and remove what the app
     does not need. Whole signed and notarized nothing. -->
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>com.apple.security.cs.allow-jit</key>
  <true/>
  <key>com.apple.security.cs.allow-unsigned-executable-memory</key>
  <true/>
  <key>com.apple.security.cs.disable-library-validation</key>
  <true/>
</dict>
</plist>
"""
    return {
        "desktop/electron/package.json": _json_text(package),
        "desktop/electron/main.js": main_js,
        "desktop/electron/preload.js": preload_js,
        "desktop/electron/entitlements.mac.plist": entitlements,
        "desktop/electron/README.md": readme,
    }


def _tauri_files(graph, frontend_dist):
    product = _product_name(graph)
    display = _display_name(product)
    tokens = _tokens(graph)
    slug = _slug(product)
    conf = {
        "$schema": "https://schema.tauri.app/config/2",
        "productName": display,
        "version": _product_version(graph),
        "identifier": _bundle_id(graph),
        "build": {
            "frontendDist": frontend_dist,
            "devUrl": "http://localhost:1420",
        },
        "app": {
            "windows": [{
                "label": "main",
                "title": display, "width": 1200, "height": 800,
                "backgroundColor": tokens["background"],
            }],
            "security": {"csp": "default-src 'self'; "
                                "script-src 'self'; "
                                "img-src 'self' data:; "
                                "style-src 'self' 'unsafe-inline'; "
                                "connect-src 'self' https: wss:; "
                                "object-src 'none'; "
                                "base-uri 'self'"},
        },
        "bundle": {
            "active": True,
            "targets": "all",
            "icon": ["../../icons/icon-48.png",
                     "../../icons/icon-128.png",
                     "../../icons/icon-256.png",
                     "../../icons/icon-512.png",
                     "../../icons/icon-1024.png"],
        },
        "_whole_scaffold": _SCAFFOLD_BANNER + " Replace any "
        "com.example identifier before any real build; Tauri v2 "
        "config shape -- verify against the installed Tauri version. "
        "This directory is src-tauri-shaped: move it to "
        "<project>/src-tauri (adjusting ../../ relative paths) or "
        "point the Tauri CLI at this config explicitly.",
    }
    cargo = f"""# {_SCAFFOLD_BANNER}
[package]
name = "{slug}"
version = "{_product_version(graph)}"
edition = "2021"

[dependencies]
# Pin real versions before use; "*" is a placeholder, not a choice.
tauri = {{ version = "*", features = [] }}

[build-dependencies]
tauri-build = {{ version = "*", features = [] }}
"""
    main_rs = f"""// {_SCAFFOLD_BANNER}
// Minimal Tauri v2 entry point. The web UI is the generated PWA
// shell (see build.frontendDist in tauri.conf.json); operations
// still go through the Whole runtime/API with the graph's actor
// permissions -- add #[tauri::command] bridges only with the same
// validation and failure branches the graph declares.
fn main() {{
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running the Tauri application");
}}
"""
    readme = f"""# {display} -- Tauri wrapper (scaffold)

{_SCAFFOLD_BANNER}

## Shape

- `tauri.conf.json` -- Tauri v2-shaped config pointing
  `build.frontendDist` at `{frontend_dist}` (the generated PWA
  shell) and bundle icons at the generated PNG set.
- `Cargo.toml` / `src/main.rs` / `build.rs` -- minimal Rust entry
  point plus the tauri-build script generate_context! requires; `*`
  dependency versions are placeholders to pin.
- `capabilities/default.json` -- Tauri v2 permission grant for the
  `main` window, least privilege (`core:default` only).
- `package.json` -- @tauri-apps/cli shape and dev/build scripts.
- Layout: this directory is *src-tauri-shaped* (config, Cargo.toml,
  capabilities and src/ side by side). Move it to
  `<your-project>/src-tauri/` and adjust the `../../` relative paths
  (frontendDist, bundle icons), or point the CLI at this config.

## To make it real (human steps, none done here)

1. Install Rust (cargo) and the Tauri CLI, plus each OS's webview
   prerequisites (WebView2 on Windows, webkit2gtk on Linux, Xcode
   CLT on macOS).
2. Replace `com.example.*` identifier, pin crate versions, run
   `cargo tauri dev` / `cargo tauri build` yourself.
3. Signing/notarization/store submission are separate account
   gates per platform, exactly as in the native checklists.
"""
    build_rs = f"""// {_SCAFFOLD_BANNER}
// Required by Tauri: generates the context (config, capabilities,
// icons) that tauri::generate_context!() embeds in src/main.rs.
fn main() {{
    tauri_build::build()
}}
"""
    # Tauri v2 capabilities: the permission grant for the main window.
    # Least privilege by default -- core:default only, no shell/fs/
    # http plugin permissions until a graph operation needs one.
    capabilities = {
        "$schema": "../gen/schemas/desktop-schema.json",
        "identifier": "default",
        "description": "Default capability for the main window; "
                       "generated by Whole, least privilege.",
        "windows": ["main"],
        "permissions": ["core:default"],
    }
    package = {
        "name": f"{slug}-tauri",
        "version": _product_version(graph),
        "private": True,
        "scripts": {
            "tauri": "tauri",
            "dev": "tauri dev",
            "build": "tauri build",
        },
        "devDependencies": {"@tauri-apps/cli": "*"},
        "_whole_scaffold": _SCAFFOLD_BANNER + " Pin the "
        "@tauri-apps/cli version; this directory is src-tauri-shaped "
        "(see README).",
    }
    return {
        "desktop/tauri/tauri.conf.json": _json_text(conf),
        "desktop/tauri/Cargo.toml": cargo,
        "desktop/tauri/build.rs": build_rs,
        "desktop/tauri/capabilities/default.json":
            _json_text(capabilities),
        "desktop/tauri/package.json": _json_text(package),
        "desktop/tauri/src/main.rs": main_rs,
        "desktop/tauri/README.md": readme,
    }


def generate_desktop_scaffold(graph, out_dir,
                              app_path="../../pwa/index.html",
                              frontend_dist="../../pwa"):
    """Write Electron + Tauri wrapper scaffolds under desktop/.

    Scaffold only: config/source shaped for each wrapper, clearly
    labelled, with placeholder identifiers and unpinned dependency
    versions. No build is attempted and nothing is downloaded --
    whether a build is even plausible here is what
    ``probe_toolchains``/``assess_platforms`` report.
    """
    display = _display_name(_product_name(graph))
    contents = {}
    contents.update(_electron_files(graph, app_path))
    contents.update(_tauri_files(graph, frontend_dist))
    contents["desktop/README.md"] = f"""# {display} -- desktop wrappers (scaffold)

{_SCAFFOLD_BANNER}

Two wrapper shapes for the same generated PWA shell:

- `electron/` -- Node/Electron; heavier, most familiar, needs
  Node + an npm install a human runs.
- `tauri/` -- Rust/Tauri; smaller binaries, needs cargo + the
  Tauri CLI + per-OS webview prerequisites.

Pick one; delete the other. Either way the furthest artifact
without its toolchain installed is this scaffold, and signing /
notarization / store review remain account-gated per platform.
Run the toolchain probe to see what this machine can actually do.
"""
    files = [_write(out_dir, rel, text)
             for rel, text in contents.items()]
    return {"files": files, "status": "scaffold",
            "built": False, "downloaded": False}


# ------------------------------------------------------------- top level

def generate_native_assets(graph, out_dir, probe=None,
                           include_icons=True, include_store=True,
                           include_desktop=True):
    """Generate all native assets for ``graph`` into ``out_dir``.

    Writes icons/, store/, desktop/, toolchain-report.json and
    native-assets-manifest.json (paths relative to out_dir, designed
    to sit beside native.py's pwa/ output in the same directory).
    ``probe`` may be a precomputed probe_toolchains() dict; by
    default the real environment is probed. Returns the manifest
    dict. No build is attempted: the manifest records why, from the
    probe, instead of claiming one.
    """
    if probe is None:
        probe = probe_toolchains()
    assessment = assess_platforms(probe)
    files, sections = [], {}
    if include_icons:
        sections["icons"] = generate_icon_set(graph, out_dir)
        files += sections["icons"]["files"]
        sections["pwa_icons"] = _merge_pwa_icons(graph, out_dir)
        files += sections["pwa_icons"].get("files", [])
    if include_store:
        sections["store"] = generate_store_assets(graph, out_dir)
        files += sections["store"]["files"]
    if include_desktop:
        sections["desktop"] = generate_desktop_scaffold(graph, out_dir)
        files += sections["desktop"]["files"]
    files.append(_write(out_dir, "toolchain-report.json", _json_text({
        "probe": probe, "assessment": assessment})))
    desktop_levels = {assessment[k]["level"]
                      for k in ("windows", "macos", "linux")}
    manifest = {
        "product": _product_name(graph),
        "targets": _targets(graph),
        "files": files + ["native-assets-manifest.json"],
        "sections": {name: {k: v for k, v in section.items()
                            if k != "listing"}
                     for name, section in sections.items()},
        "toolchain": {
            name: {"present": entry["present"],
                   "version": entry["version"]}
            for name, entry in probe.get("tools", {}).items()},
        "assessment": assessment,
        "build": {
            "attempted": False,
            "reason": ("desktop level here is "
                       + "/".join(sorted(desktop_levels))
                       + "; building needs the wrapper toolchain "
                         "plus a dependency install, and nothing "
                         "is downloaded by Whole"),
        },
        "honest_limits": [
            "Icons and store assets are generated files; screenshots "
            "are a spec, not captures.",
            "Privacy/data-safety declaration is a draft with open "
            "questions; a human must answer them before submission.",
            "Desktop wrappers are scaffolds; no binary was built, "
            "signed or submitted, and no account/fee was handled.",
            "PWA PNG icons merge only when generate_native ran first "
            "on this directory; regenerate in CLI order (native, "
            "then assets) or the manifest reverts to SVG-only.",
            "Category and keywords are documented guesses from the "
            "graph, to confirm before submission.",
        ],
    }
    _write(out_dir, "native-assets-manifest.json", _json_text(manifest))
    return manifest


# ---------------------------------------------------- scaffold audit (rc3)

def audit_desktop_scaffold(out_dir, graph=None):
    """Audit the Electron + Tauri scaffolds under ``out_dir/desktop``.

    Required per scaffold -- Electron: package.json (name, semver
    version, main entry that exists, start/dist scripts, electron +
    electron-builder devDependencies, build.appId/productName/files,
    extraResources covering the whole pwa/ shell, win/mac/linux
    targets with existing icons, mac hardenedRuntime + entitlements
    file), main.js (sandboxed window: contextIsolation on,
    nodeIntegration off, sandbox on; permission requests denied;
    external navigation handed to the system browser; packaged vs
    dev app path), preload.js, entitlements.mac.plist, README.
    Tauri: tauri.conf.json (productName, version, identifier,
    build.frontendDist that exists, labelled main window, CSP,
    active bundle with existing icons incl. 512), Cargo.toml
    (package name/version, tauri + tauri-build deps), build.rs
    (tauri_build::build), capabilities/default.json (grants the main
    window, least-privilege core:default), package.json
    (@tauri-apps/cli + scripts), src/main.rs, README.

    Cross-scaffold: one version everywhere and one bundle id,
    synced with the graph when given (product version/bundle_id,
    else the 0.1.0 / com.example defaults). Placeholder bundle ids,
    unpinned ``*`` dependencies and the src-tauri-shaped layout are
    warnings -- honest gates, not structural gaps. Missing entry
    points/icons (scaffold generated without native/icons) are
    errors: the audit reports the tree as it is.
    """
    root = Path(out_dir)
    errors, warnings = [], []
    checks = {"electron": {}, "tauri": {}, "sync": {}}

    def check(section, name, condition, error):
        checks[section][name] = bool(condition)
        if not condition:
            errors.append(error)
        return bool(condition)

    def read_json(relative):
        path = root / relative
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def read_text(relative):
        path = root / relative
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return None

    def resolves(base_relative, reference):
        """True when reference (relative to a scaffold dir) exists."""
        if not reference or not isinstance(reference, str):
            return False
        return (root / base_relative / reference).exists()

    expected_version = _product_version(graph) if graph else None
    expected_bundle = _bundle_id(graph) if graph else None
    versions, bundle_ids = {}, {}

    # ---- Electron
    e_dir = "desktop/electron"
    package = read_json(f"{e_dir}/package.json")
    check("electron", "package.json", isinstance(package, dict),
          "desktop/electron/package.json missing or invalid JSON")
    package = package if isinstance(package, dict) else {}
    versions["electron"] = package.get("version")
    build = package.get("build") if isinstance(
        package.get("build"), dict) else {}
    bundle_ids["electron"] = build.get("appId")
    check("electron", "name", bool(package.get("name")),
          "electron package.json has no name")
    check("electron", "version_semver",
          bool(_SEMVER_RE.match(str(package.get("version") or ""))),
          f"electron version {package.get('version')!r} is not semver")
    main_entry = package.get("main")
    check("electron", "main_entry",
          bool(main_entry) and resolves(e_dir, main_entry),
          f"electron main entry {main_entry!r} does not exist")
    scripts = package.get("scripts") or {}
    check("electron", "scripts",
          "electron" in str(scripts.get("start") or "")
          and "electron-builder" in str(scripts.get("dist") or ""),
          "electron scripts must include start (electron .) and "
          "dist (electron-builder)")
    dev_deps = package.get("devDependencies") or {}
    check("electron", "dev_dependencies",
          "electron" in dev_deps and "electron-builder" in dev_deps,
          "electron devDependencies must declare electron and "
          "electron-builder")
    if any(str(v).strip() == "*" for v in dev_deps.values()):
        warnings.append("electron dependency versions are unpinned "
                        "('*'); pin them before any real build")
    check("electron", "app_id",
          bool(_BUNDLE_ID_RE.match(str(build.get("appId") or ""))),
          f"electron build.appId {build.get('appId')!r} is not a "
          "reverse-domain identifier")
    check("electron", "product_name", bool(build.get("productName")),
          "electron build.productName is missing")
    build_files = build.get("files") or []
    check("electron", "build_files",
          main_entry in build_files and "preload.js" in build_files,
          "electron build.files must include the main entry and "
          "preload.js")
    extra = build.get("extraResources") or []
    pwa_resource = next((entry for entry in extra
                         if isinstance(entry, dict)
                         and str(entry.get("to")) == "pwa"), None)
    check("electron", "pwa_extra_resources",
          pwa_resource is not None
          and resolves(e_dir, pwa_resource.get("from")),
          "electron build.extraResources must copy the generated "
          "pwa/ shell (from a path that exists) to resources/pwa; "
          "index.html alone breaks external-asset builds")
    for platform_name in ("win", "mac", "linux"):
        section = build.get(platform_name) or {}
        check("electron", f"{platform_name}_target_icon",
              bool(section.get("target"))
              and resolves(e_dir, section.get("icon")),
              f"electron build.{platform_name} needs a target and an "
              "icon file that exists (generate the icon set)")
    mac = build.get("mac") or {}
    check("electron", "mac_hardened_runtime",
          mac.get("hardenedRuntime") is True
          and resolves(e_dir, mac.get("entitlements")),
          "electron mac build needs hardenedRuntime and an "
          "entitlements file that exists (notarization shape)")
    main_js = read_text(f"{e_dir}/main.js") or ""
    check("electron", "main.js", bool(main_js),
          "desktop/electron/main.js is missing")
    for flag, needle in (("context_isolation", "contextIsolation: true"),
                         ("node_integration_off", "nodeIntegration: false"),
                         ("sandbox", "sandbox: true"),
                         ("permission_deny", "setPermissionRequestHandler"),
                         ("window_open_deny", "setWindowOpenHandler"),
                         ("packaged_path", "process.resourcesPath")):
        check("electron", flag, needle in main_js,
              f"electron main.js is missing {needle}")
    entry_match = re.search(r'path\.join\(__dirname, "([^"]+)"\)', main_js)
    check("electron", "app_entry_exists",
          bool(entry_match) and resolves(e_dir, entry_match.group(1)),
          "electron main.js app entry "
          f"{entry_match.group(1) if entry_match else None!r} does "
          "not exist (generate the PWA first)")
    check("electron", "preload.js",
          read_text(f"{e_dir}/preload.js") is not None,
          "desktop/electron/preload.js is missing")
    check("electron", "readme",
          "SCAFFOLD ONLY" in (read_text(f"{e_dir}/README.md") or ""),
          "desktop/electron/README.md missing or not labelled scaffold")

    # ---- Tauri
    t_dir = "desktop/tauri"
    conf = read_json(f"{t_dir}/tauri.conf.json")
    check("tauri", "tauri.conf.json", isinstance(conf, dict),
          "desktop/tauri/tauri.conf.json missing or invalid JSON")
    conf = conf if isinstance(conf, dict) else {}
    versions["tauri_conf"] = conf.get("version")
    bundle_ids["tauri"] = conf.get("identifier")
    check("tauri", "product_name", bool(conf.get("productName")),
          "tauri productName is missing")
    check("tauri", "version_semver",
          bool(_SEMVER_RE.match(str(conf.get("version") or ""))),
          f"tauri version {conf.get('version')!r} is not semver")
    check("tauri", "identifier",
          bool(_BUNDLE_ID_RE.match(str(conf.get("identifier") or ""))),
          f"tauri identifier {conf.get('identifier')!r} is not a "
          "reverse-domain identifier")
    conf_build = conf.get("build") or {}
    check("tauri", "frontend_dist",
          resolves(t_dir, conf_build.get("frontendDist")),
          "tauri build.frontendDist "
          f"{conf_build.get('frontendDist')!r} does not exist "
          "(generate the PWA first)")
    windows = (conf.get("app") or {}).get("windows") or []
    window = windows[0] if windows and isinstance(windows[0], dict) else {}
    check("tauri", "main_window",
          window.get("label") == "main" and bool(window.get("title")),
          "tauri app.windows[0] needs label 'main' and a title")
    csp = ((conf.get("app") or {}).get("security") or {}).get("csp") or ""
    check("tauri", "csp", "default-src 'self'" in csp,
          "tauri app.security.csp must start from default-src 'self'")
    if "'unsafe-inline'" in csp:
        warnings.append("tauri CSP allows style 'unsafe-inline' for "
                        "the generated shell; tighten it when the "
                        "app's styles are external")
    bundle = conf.get("bundle") or {}
    icons = bundle.get("icon") or []
    check("tauri", "bundle_active", bundle.get("active") is True
          and bool(bundle.get("targets")),
          "tauri bundle must be active with targets")
    check("tauri", "bundle_icons",
          bool(icons) and all(resolves(t_dir, icon) for icon in icons)
          and any("512" in str(icon) for icon in icons),
          "tauri bundle.icon must list existing icon files "
          "including a 512 (generate the icon set)")
    cargo = read_text(f"{t_dir}/Cargo.toml") or ""
    cargo_version = re.search(
        r"\[package\][^\[]*?^version\s*=\s*\"([^\"]+)\"", cargo,
        re.S | re.M)
    versions["cargo"] = cargo_version.group(1) if cargo_version else None
    check("tauri", "cargo_package",
          bool(re.search(r"\[package\][^\[]*?^name\s*=", cargo, re.S | re.M))
          and versions["cargo"] is not None,
          "tauri Cargo.toml needs [package] name and version")
    check("tauri", "cargo_deps",
          re.search(r"^tauri\s*=", cargo, re.M) is not None
          and re.search(r"^tauri-build\s*=", cargo, re.M) is not None,
          "tauri Cargo.toml must depend on tauri and tauri-build")
    if 'version = "*"' in cargo:
        warnings.append("tauri crate versions are unpinned ('*'); "
                        "pin them before any real build")
    build_rs = read_text(f"{t_dir}/build.rs") or ""
    check("tauri", "build_rs", "tauri_build::build()" in build_rs,
          "desktop/tauri/build.rs missing or does not call "
          "tauri_build::build() (generate_context! needs it)")
    capabilities = read_json(f"{t_dir}/capabilities/default.json")
    check("tauri", "capabilities", isinstance(capabilities, dict),
          "desktop/tauri/capabilities/default.json missing or "
          "invalid JSON (Tauri v2 permission grant)")
    capabilities = capabilities if isinstance(capabilities, dict) else {}
    check("tauri", "capability_windows",
          "main" in (capabilities.get("windows") or []),
          "tauri capability must grant the 'main' window")
    permissions = capabilities.get("permissions") or []
    check("tauri", "capability_permissions",
          "core:default" in permissions,
          "tauri capability permissions must include core:default")
    broad = [perm for perm in permissions
             if isinstance(perm, str) and perm != "core:default"]
    if broad:
        warnings.append("tauri capability grants beyond core:default: "
                        + ", ".join(broad)
                        + "; each needs a graph operation that "
                          "requires it")
    t_package = read_json(f"{t_dir}/package.json")
    check("tauri", "package.json", isinstance(t_package, dict),
          "desktop/tauri/package.json missing or invalid JSON")
    t_package = t_package if isinstance(t_package, dict) else {}
    versions["tauri_package"] = t_package.get("version")
    t_deps = t_package.get("devDependencies") or {}
    t_scripts = t_package.get("scripts") or {}
    check("tauri", "cli_dependency",
          "@tauri-apps/cli" in t_deps
          and "tauri" in str(t_scripts.get("dev") or "")
          and "tauri" in str(t_scripts.get("build") or ""),
          "tauri package.json must declare @tauri-apps/cli and "
          "dev/build scripts")
    if str(t_deps.get("@tauri-apps/cli")).strip() == "*":
        warnings.append("@tauri-apps/cli version is unpinned ('*'); "
                        "pin it before any real build")
    main_rs = read_text(f"{t_dir}/src/main.rs") or ""
    check("tauri", "main_rs",
          "tauri::Builder" in main_rs
          and "generate_context!" in main_rs,
          "desktop/tauri/src/main.rs missing Builder/generate_context!")
    check("tauri", "readme",
          "SCAFFOLD ONLY" in (read_text(f"{t_dir}/README.md") or ""),
          "desktop/tauri/README.md missing or not labelled scaffold")
    warnings.append("desktop/tauri is src-tauri-shaped; move it to "
                    "<project>/src-tauri (adjusting ../../ paths) or "
                    "point the Tauri CLI at its config explicitly")

    # ---- cross-scaffold sync
    distinct_versions = {value for value in versions.values() if value}
    check("sync", "one_version", len(distinct_versions) == 1,
          f"scaffold versions drift: {versions}")
    distinct_bundles = {value for value in bundle_ids.values() if value}
    check("sync", "one_bundle_id", len(distinct_bundles) == 1,
          f"scaffold bundle ids drift: {bundle_ids}")
    if expected_version is not None:
        check("sync", "version_matches_graph",
              distinct_versions == {expected_version},
              f"scaffold version {distinct_versions} != graph "
              f"product version {expected_version!r} (declare "
              "version: in the product block to change it)")
    if expected_bundle is not None:
        check("sync", "bundle_matches_graph",
              distinct_bundles == {expected_bundle},
              f"scaffold bundle id {distinct_bundles} != graph "
              f"bundle id {expected_bundle!r}")
    if any(str(value).startswith("com.example.")
           for value in distinct_bundles):
        warnings.append("bundle id is the com.example placeholder; "
                        "declare bundle_id: in the product block (an "
                        "identifier you own) before any store build")
    warnings.append("no wrapper binary was built; toolchains, "
                    "dependency installs, signing/notarization and "
                    "store review remain gated")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "checks": checks, "versions": versions,
            "bundle_ids": bundle_ids}
