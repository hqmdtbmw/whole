"""Whole Systems rc2: a boot-image-*shaped* artifact. NOT a kernel.

This emits the three artefacts a Multiboot kernel project starts
with — a Multiboot v1 header (magic/flags/checksum, 4-byte aligned),
a linker script placing it at 1MiB, and a README — plus a manifest
with hashes. It deliberately contains **no executable code**: the
binary payload after the header is an ASCII label saying so, the
linker script references an ``_start`` nobody provides, and every
file is labelled NOT A BOOTABLE KERNEL.

Why emit it at all? So the distance is concrete and inspectable: a
bootable kernel additionally needs entry code, CPU mode transitions,
a stack, paging, interrupt tables, an allocator, drivers per device
family and hardware bring-up. None of that is generated here, and
nothing in this module should be described as booting. See
docs/SYSTEMS.md, honest limits.
"""
import hashlib
import json
import os
import struct

MULTIBOOT_MAGIC = 0x1BADB002
FLAG_ALIGN_MODULES = 0x1
FLAG_MEMORY_INFO = 0x2
FLAG_VIDEO_MODE = 0x4
_KNOWN_FLAGS = FLAG_ALIGN_MODULES | FLAG_MEMORY_INFO | FLAG_VIDEO_MODE
NOT_BOOTABLE_LABEL = "WHOLE-NOT-A-BOOTABLE-KERNEL"


class BootImageError(ValueError):
    """Structured refusal, checker-shaped diagnostics."""

    def __init__(self, message, repair):
        self.diagnostics = [{
            "code": "BOOT001", "severity": "error", "node": None,
            "line": None, "message": message,
            "impact": ["no boot-image artifact was produced"],
            "repair": repair,
        }]
        super().__init__(message)


def multiboot_header(flags=FLAG_ALIGN_MODULES | FLAG_MEMORY_INFO):
    """12-byte Multiboot v1 header: magic, flags, checksum.

    ``(magic + flags + checksum) mod 2**32 == 0`` is the invariant a
    Multiboot bootloader checks. Unknown flag bits (including the
    a.out-kludge bit, which needs address fields this artifact does
    not provide) are refused rather than emitted.
    """
    if not isinstance(flags, int) or isinstance(flags, bool) \
            or flags < 0 or flags & ~_KNOWN_FLAGS:
        raise BootImageError(
            f"unsupported Multiboot flags {flags!r}",
            "Use only FLAG_ALIGN_MODULES (0x1), FLAG_MEMORY_INFO "
            "(0x2) and FLAG_VIDEO_MODE (0x4); the a.out kludge and "
            "address fields are not provided by this artifact.")
    checksum = (-(MULTIBOOT_MAGIC + flags)) & 0xFFFFFFFF
    return struct.pack("<III", MULTIBOOT_MAGIC, flags, checksum)


def validate_multiboot_header(data):
    """Problem strings for a header blob (empty = header is sane).

    Checks length, magic and the checksum invariant only. A sane
    header does not make anything bootable.
    """
    problems = []
    if len(data) < 12:
        return [f"header too short: {len(data)} byte(s), need 12"]
    magic, flags, checksum = struct.unpack("<III", bytes(data[:12]))
    if magic != MULTIBOOT_MAGIC:
        problems.append(f"bad magic 0x{magic:08X}, "
                        f"expected 0x{MULTIBOOT_MAGIC:08X}")
    if flags & ~_KNOWN_FLAGS:
        problems.append(f"unknown flag bits set: 0x{flags:08X}")
    if (magic + flags + checksum) & 0xFFFFFFFF != 0:
        problems.append("checksum invariant broken: "
                        "(magic + flags + checksum) mod 2^32 != 0")
    return problems


def emit_linker_script(product="Whole"):
    return f"""/* {product} linker script shape, ejected by Whole (rc2).
 *
 * NOT A BOOTABLE KERNEL: this script references an _start entry
 * point that Whole does not provide, because Whole generates no
 * entry code, stack, paging or interrupt setup. It is the layout a
 * Multiboot kernel would start from, kept inspectable on purpose.
 */
ENTRY(_start)

SECTIONS
{{
    /* Multiboot headers must sit in the first 8KiB, 4-byte aligned;
       kernels conventionally load at 1MiB. */
    . = 1M;

    .multiboot ALIGN(4K) :
    {{
        *(.multiboot)
    }}

    .text ALIGN(4K) :
    {{
        *(.text)
    }}

    .rodata ALIGN(4K) :
    {{
        *(.rodata)
    }}

    .data ALIGN(4K) :
    {{
        *(.data)
    }}

    .bss ALIGN(4K) :
    {{
        *(COMMON)
        *(.bss)
    }}
}}
"""


def _readme(product, flags):
    return f"""# {product} — boot-image-shaped artifact

**NOT A BOOTABLE KERNEL.** Nothing in this directory boots, and
nothing here should be described as an operating system image.

What is actually here:

- `multiboot_header.bin` — a 12-byte Multiboot v1 header
  (magic `0x1BADB002`, flags `0x{flags:08X}`, checksum satisfying
  `(magic + flags + checksum) mod 2^32 == 0`), followed by the ASCII
  label `{NOT_BOOTABLE_LABEL}`. There is no executable code in the
  file; the label is the payload, on purpose.
- `linker.ld` — a linker script shape (load at 1MiB, `.multiboot`
  first). It names `ENTRY(_start)`, which nobody provides.
- `manifest.json` — file hashes and this same warning, machine
  readable.

What a bootable kernel would still need, none of it generated here:
entry code and a stack, CPU mode transitions, paging and a memory
allocator, interrupt/exception tables, a timer and console driver,
context switching, per-device drivers, and hardware bring-up and
testing. That is a multi-year toolchain and hardware effort; see
`docs/SYSTEMS.md` in the Whole repository for the honest roadmap.
"""


def bootimage_files(graph=None, flags=FLAG_ALIGN_MODULES
                    | FLAG_MEMORY_INFO):
    """{relative_path: bytes|str} for the artifact bundle."""
    from . import systems as _systems
    product = _systems._product_name(graph) if graph else "Whole"
    header = multiboot_header(flags)
    problems = validate_multiboot_header(header)
    if problems:  # defensive: our own header must satisfy the check
        raise BootImageError("; ".join(problems),
                             "This is a Whole bug; report it.")
    binary = header + NOT_BOOTABLE_LABEL.encode("ascii") + b"\n"
    files = {
        os.path.join("boot", "multiboot_header.bin"): binary,
        os.path.join("boot", "linker.ld"): emit_linker_script(product),
        os.path.join("boot", "README-BOOTIMAGE.md"):
            _readme(product, flags),
    }
    manifest = {
        "product": product,
        "artifact": "boot-image-shaped",
        "bootable": False,
        "warning": "NOT A BOOTABLE KERNEL: header + linker script "
                   "shape only, no executable code.",
        "multiboot": {
            "magic": f"0x{MULTIBOOT_MAGIC:08X}",
            "flags": flags,
            "header_bytes": len(header),
            "checksum_invariant":
                "(magic + flags + checksum) mod 2^32 == 0",
        },
        "files": {
            relative: {
                "bytes": len(content if isinstance(content, bytes)
                             else content.encode("utf-8")),
                "sha256": hashlib.sha256(
                    content if isinstance(content, bytes)
                    else content.encode("utf-8")).hexdigest(),
            }
            for relative, content in sorted(files.items())
        },
    }
    files[os.path.join("boot", "manifest.json")] = \
        json.dumps(manifest, indent=2) + "\n"
    return files


def write_bootimage(graph, out_dir, flags=FLAG_ALIGN_MODULES
                    | FLAG_MEMORY_INFO):
    """Write the artifact under out_dir/boot/. Returns a summary dict
    whose ``bootable`` is always False."""
    files = bootimage_files(graph, flags=flags)
    written = []
    for relative, content in files.items():
        path = os.path.join(os.fspath(out_dir), relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        with open(path, mode) as handle:
            handle.write(content)
        written.append(relative)
    return {"files": sorted(written), "bootable": False,
            "warning": "NOT A BOOTABLE KERNEL"}


CLI_WIRING = '''\
# Coordinator: add "systems-bootimage" to cli.py choices; dispatch:
#   from .bootimage import write_bootimage, BootImageError
#   graph = _load(args.file, args.registry)
#   result = write_bootimage(graph, args.out or "dist-systems")
#   print(json.dumps(result, indent=2))  # bootable: false, always
# Help text must say: boot-image-shaped artifact, NOT a bootable kernel.
'''
