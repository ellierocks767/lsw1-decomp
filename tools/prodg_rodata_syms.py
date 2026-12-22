#!/usr/bin/env python3
"""Give anonymous ProDG `.rodata` literal pools an end marker for objdiff.

ProDG GCC (`cc1.exe`) emits constant pool literals (`.LC*`) into `.rodata`
without `.type`/`.size` directives, so GNU `as` strips those local labels from
`.symtab` and keeps only section-relative relocations. DTK's split target
objects define sized `OBJECT` symbols (`lbl_*`) all the way to the end of
`.rodata`.

When objdiff diffs `.rodata`, it trims a section to the end of its last sized
symbol (`max(st_value + st_size)`). Any ProDG unit whose `.rodata` ends with
anonymous `.LC*` literals rather than a named `static const` therefore has its
trailing literals dropped by objdiff, scoring below 100% (or 0% when `.rodata`
has no named `static const` at all) even when `verify_unit.py --sections .rodata`
proves the entire section byte-for-byte identical to retail.

Adding a one-byte local `STT_OBJECT` symbol at `sh_size - 1` when no existing
`.rodata` symbol already reaches the end of the section tells objdiff the true
extent emitted by `cc1` without changing any section bytes, relocations, symbol
addresses or linked DOL output, and without covering interior relocation targets.

Usage: prodg_rodata_syms.py OBJECT   (rewrites OBJECT in place; prodg_cc.py runs it)
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from strip_unused import (  # noqa: E402
    Elf,
    SHT_RELA,
    SHT_SYMTAB,
    STB_LOCAL,
    STT_OBJECT,
    STT_SECTION,
)

STT_FILE = 4
POOL_END_NAME = ".rodata_pool_end"


def add_rodata_end_symbol(elf: Elf) -> int:
    """Append a local 1-byte marker at `.rodata` end when trailing bytes have no symbol.

    Returns 1 when added, 0 when `.rodata` is absent, empty, or already covered.
    """
    if ".rodata" not in elf.names:
        return 0
    ro_idx = elf.names.index(".rodata")
    ro_size = len(elf.contents[ro_idx])
    if ro_size == 0:
        return 0
    symtab = next((i for i, sh in enumerate(elf.sections) if sh[1] == SHT_SYMTAB), None)
    if symtab is None:
        return 0
    strtab = elf.sections[symtab][6]
    sh_info = elf.sections[symtab][7]
    syms = [list(struct.unpack_from(">IIIBBH", elf.contents[symtab], o))
            for o in range(0, len(elf.contents[symtab]), 16)]
    max_end = 0
    for s in syms:
        if s[5] == ro_idx and (s[3] & 15) not in (STT_SECTION, STT_FILE):
            max_end = max(max_end, s[1] + s[2])
    if max_end >= ro_size:
        return 0
    name_off = len(elf.contents[strtab])
    elf.contents[strtab] += POOL_END_NAME.encode() + b"\x00"
    new_sym = [name_off, ro_size - 1, 1, (STB_LOCAL << 4) | STT_OBJECT, 0, ro_idx]
    syms.insert(sh_info, new_sym)
    elf.sections[symtab][7] = sh_info + 1
    elf.contents[symtab] = bytearray().join(struct.pack(">IIIBBH", *s) for s in syms)
    for i, sh in enumerate(elf.sections):
        if sh[1] != SHT_RELA:
            continue
        body = elf.contents[i]
        recs = []
        for o in range(0, len(body), 12):
            r_off, r_info, r_add = struct.unpack_from(">IIi", body, o)
            sym_i = r_info >> 8
            if sym_i >= sh_info:
                sym_i += 1
            recs.append(struct.pack(">IIi", r_off, (sym_i << 8) | (r_info & 0xFF), r_add))
        elf.contents[i] = bytearray().join(recs)
    return 1


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    elf = Elf(path.read_bytes())
    if add_rodata_end_symbol(elf):
        elf.write(path)


if __name__ == "__main__":
    main()
