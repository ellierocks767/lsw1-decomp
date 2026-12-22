#!/usr/bin/env python3
"""Generate alignment-preserving ProDG .bss-only units for COMMON ranges.

    python3 tools/common_promote.py --range 0x8030FE80 0x803124D0
    python3 tools/common_promote.py --range 0x8030FE80 0x803124D0 --unit common/nucore_common.c --write

COMMON (.bss from 0x8030FE80) sits after every object's own .bss, so assigning a
COMMON slice to its referencing TU cycles DTK link order. Instead, each counted
slice is a .bss-only unit placed in retail address order. ProDG aligns u8[] arrays
to 4 bytes, which shifts symbols at 1- or 2-byte offsets or after non-4-byte sizes.
This tool selects scalars, 4-aligned u8[] arrays, header types, or packed structs
with explicit aligned(N) so every symbol lands at its exact retail offset and size,
and refuses any interior gap that natural power-of-2 alignment cannot explain.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import bss_owners  # noqa: E402

VERSION = "GL5E4F"
SYMBOLS = ROOT / "config" / VERSION / "symbols.txt"
SPLITS = ROOT / "config" / VERSION / "splits.txt"
CONFIGURE = ROOT / "configure.py"
ATTR = '__attribute__((section(".bss")))'
MAX_GAP_ALIGN = 32

# Header-declared COMMON symbols: name -> (include_path, decl_prefix, expected_size, natural_align)
TYPED_COMMON: dict[str, tuple[str, str, int, int]] = {
    "gMenuStack": ("game/gamemenu.h", "MenuFrame gMenuStack[10]", 0x8C0, 4),
}


def align_gap(pos: int, target: int) -> int | None:
    """Smallest power-of-2 alignment in [2, MAX_GAP_ALIGN] advancing POS to TARGET, else None."""
    if target <= pos:
        return None
    align = 2
    while align <= MAX_GAP_ALIGN:
        if ((pos + align - 1) & ~(align - 1)) == target:
            return align
        align *= 2
    return None


def emit_symbol(
    addr: int,
    size: int,
    name: str,
    req_align: int | None,
    typed: dict[str, tuple[str, str, int, int]] = TYPED_COMMON,
) -> tuple[str, str | None]:
    """Return (C definition line, optional extra header) for one COMMON symbol."""
    if name in typed:
        hdr, decl, expected_size, natural_align = typed[name]
        if size == expected_size and addr % natural_align == 0 and req_align in (None, natural_align):
            return f"{decl} {ATTR};", hdr

    if req_align is None:
        if size == 1:
            return f"u8 {name} {ATTR};", None
        if size == 2 and addr % 2 == 0:
            return f"u16 {name} {ATTR};", None
        if size == 4 and addr % 4 == 0:
            return f"u32 {name} {ATTR};", None
        if addr % 4 == 0 and size % 4 == 0:
            return f"u8 {name}[0x{size:X}] {ATTR};", None
        return f"struct __attribute__((packed)) {{ u8 b[0x{size:X}]; }} {name} {ATTR};", None

    if req_align == 2 and size == 2 and addr % 2 == 0:
        return f"u16 {name} {ATTR};", None
    if req_align == 4 and size == 4 and addr % 4 == 0:
        return f"u32 {name} {ATTR};", None
    if req_align == 4 and addr % 4 == 0 and size % 4 == 0:
        return f"u8 {name}[0x{size:X}] {ATTR};", None
    return (
        f"struct __attribute__((packed)) {{ u8 b[0x{size:X}]; }} {name} "
        f'__attribute__((section(".bss"), aligned({req_align})));',
        None,
    )


def render_unit(
    start: int,
    end: int,
    symbols: dict[str, tuple[int, int]],
    typed: dict[str, tuple[str, str, int, int]] = TYPED_COMMON,
) -> tuple[str, int]:
    """Render a ProDG .bss-only C unit covering [start, end), or raise ValueError."""
    if start < bss_owners.COMMON_START:
        raise ValueError(f"start 0x{start:08X} is below COMMON_START 0x{bss_owners.COMMON_START:08X}")
    if end <= start:
        raise ValueError(f"empty range 0x{start:08X}..0x{end:08X}")
    if start % 8 != 0:
        raise ValueError(f"start 0x{start:08X} is not 8-aligned")

    in_range = sorted(
        (addr, size, name)
        for name, (addr, size) in symbols.items()
        if start <= addr < end
    )
    if not in_range:
        raise ValueError(f"no .bss symbols in 0x{start:08X}..0x{end:08X}")
    if in_range[0][0] != start:
        raise ValueError(
            f"first symbol {in_range[0][2]} at 0x{in_range[0][0]:08X} leaves untiled head from 0x{start:08X}"
        )

    pos = start
    included: set[str] = set()
    defs: list[str] = []
    for addr, size, name in in_range:
        if size <= 0:
            raise ValueError(f"{name} has non-positive size {size}")
        if addr < pos:
            raise ValueError(f"{name} at 0x{addr:08X} overlaps previous symbol ending at 0x{pos:08X}")
        if addr + size > end:
            raise ValueError(f"{name} ends at 0x{addr + size:08X}, past range end 0x{end:08X}")
        req_align = None
        if addr > pos:
            req_align = align_gap(pos, addr)
            if req_align is None:
                raise ValueError(
                    f"unexplained {addr - pos} B gap 0x{pos:08X}..0x{addr:08X} before {name}"
                )
        line, hdr = emit_symbol(addr, size, name, req_align, typed)
        # Emit header includes inline right before the symbol they declare:
        # ProDG emits variables in first-declaration order, so an early extern
        # in a top-of-file header would move that symbol ahead of earlier ones.
        if hdr and hdr not in included:
            included.add(hdr)
            defs.append(f'#include "{hdr}"')
        defs.append(line)
        pos = addr + size

    if pos != end:
        raise ValueError(f"symbols end at 0x{pos:08X}, leaving 0x{end - pos:X} B untiled before 0x{end:08X}")

    lines = ['#include "types.h"', ""]
    lines.extend(defs)
    lines.append("")
    return "\n".join(lines), len(in_range)


def insert_common_split(text: str, unit_rel: str, start: int, end: int) -> str:
    """Insert a .bss-only unit entry into splits.txt in retail address order."""
    if f"\n{unit_rel}:\n" in text or text.startswith(f"{unit_rel}:\n"):
        raise ValueError(f"{unit_rel} already exists in splits.txt")

    entry = f"{unit_rel}:\n\t.bss        start:0x{start:08X} end:0x{end:08X}\n\n"
    block_re = re.compile(
        r"^((?:common/|nu3dx/nuanim_bss)[^\n:]+):\n\t\.bss\s+start:0x([0-9A-Fa-f]+)\s+end:0x([0-9A-Fa-f]+)\n\n?",
        re.M,
    )
    blocks = list(block_re.finditer(text))
    if not blocks:
        raise ValueError("no existing COMMON split block found in splits.txt")

    for m in blocks:
        b_start, b_end = int(m[2], 16), int(m[3], 16)
        if not (end <= b_start or start >= b_end):
            raise ValueError(f"0x{start:08X}..0x{end:08X} overlaps {m[1]} (0x{b_start:08X}..0x{b_end:08X})")

    for m in blocks:
        if start < int(m[2], 16):
            return text[: m.start()] + entry + text[m.start() :]
    last = blocks[-1]
    ins = last.end()
    prefix = text[:ins]
    if not prefix.endswith("\n\n"):
        prefix = prefix.rstrip("\n") + "\n\n"
    return prefix + entry + text[ins:].lstrip("\n")


def insert_configure_object(text: str, unit_rel: str, before_unit: str | None = None) -> str:
    """Insert Object(Matching, unit_rel, ...) in configure.py beside the other COMMON objects."""
    if f'"{unit_rel}"' in text:
        raise ValueError(f"{unit_rel} already exists in configure.py")
    line = (
        f'            Object(Matching, "{unit_rel}", compiler="prodg", '
        'compiler_version=PRODG_VERSION, cflags=cflags_prodg),\n'
    )
    if before_unit is not None:
        pat = re.compile(rf'^[ \t]*Object\([^,]+,\s*"{re.escape(before_unit)}"[^\n]*\n', re.M)
        m = pat.search(text)
        if m:
            return text[: m.start()] + line + text[m.start() :]
    anchor = '            Object(Matching, "nucore/ngc/nuerror_ngc.c"'
    idx = text.find(anchor)
    if idx < 0:
        raise ValueError("could not locate COMMON object block in configure.py")
    return text[:idx] + line + text[idx:]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--range", nargs=2, metavar=("START", "END"), required=True, help="hex start and end")
    ap.add_argument("--unit", help="relative unit path under src/, e.g. common/nucore_common.c")
    ap.add_argument("--write", action="store_true", help="write source file and update splits.txt and configure.py")
    args = ap.parse_args(argv)

    start = int(args.range[0], 16)
    end = int(args.range[1], 16)
    symbols = bss_owners.parse_symbols(SYMBOLS.read_text())
    src_text, count = render_unit(start, end, symbols)

    if not args.write:
        print(f"// {end - start:,} B, {count} symbols: 0x{start:08X}..0x{end:08X}")
        print(src_text)
        return 0

    if not args.unit:
        ap.error("--write requires --unit")
    unit_rel = args.unit
    src_path = ROOT / "src" / unit_rel
    src_path.parent.mkdir(parents=True, exist_ok=True)
    src_path.write_text(src_text)
    SPLITS.write_text(insert_common_split(SPLITS.read_text(), unit_rel, start, end))
    CONFIGURE.write_text(insert_configure_object(CONFIGURE.read_text(), unit_rel))
    print(f"wrote src/{unit_rel} ({end - start:,} B, {count} symbols)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
