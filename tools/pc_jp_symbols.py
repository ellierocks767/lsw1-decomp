#!/usr/bin/env python3
"""
Carry GC symbol names to pc_jp_retail (Japanese 1.0 PC exe) addresses.

Merges the pairs from tools/pc_gc_anchors.py (functions and globals) with the
confirmed rows in docs/symbol_donors/pc_jp_pairs.tsv and pc_jp_globals.tsv,
names every row with its current GC name from config/GL5E4F/symbols.txt, and
ranks it by how far it has been checked:

  confirmed   read on both sides (pc_jp_pairs.tsv, pc_jp_globals.tsv)
  strong      function paired by unique shared strings, or the independent audit
              reads it `supported`
  partial     function audit `partial`; a global used at the same x86 address by
              every paired function that uses either (gc_pc_globals.tsv)
  unverified  function audit `unchecked` or `weak`

x86 function sizes run to the next x86 function start, so they are upper bounds.
PC data sizes are not known (struct layouts differ from GC), so data rows carry
the GC size only. An address inside a GC function (a patch site) does not carry
to x86: coverage reports its containing function's pair instead.

Subcommands:
  export     write build/pc_analysis/pc_jp_symbols.tsv (default)
  coverage   count rows per tier; with --want FILE, report each wanted address
  header     write a C++ header for the wanted addresses, Cantina RetailSymbols.h style

Usage:
    python3 tools/pc_jp_symbols.py
    python3 tools/pc_jp_symbols.py coverage --want docs/symbol_donors/pc_jp_wanted.tsv
    python3 tools/pc_jp_symbols.py header --want docs/symbol_donors/pc_jp_wanted.tsv \\
        --out build/pc_analysis/Lsw1PcSymbols.h [--min-tier strong] [--allow-missing]
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import re
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import pc_gc_anchors  # noqa: E402
from string_xrefs import SYMBOLS, Symbol, parse_symbols  # noqa: E402

TIERS = ("confirmed", "strong", "partial", "unverified")
GLOBALS = ROOT / "docs/symbol_donors/pc_jp_globals.tsv"
WANTED = ROOT / "docs/symbol_donors/pc_jp_wanted.tsv"
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Entry:
    kind: str        # function or data
    name: str        # current GC name
    gc_addr: int
    gc_size: int
    pc_addr: int
    pc_size: int     # 0 when unknown (data)
    tier: str
    method: str
    audit: str


@dataclass(frozen=True)
class Want:
    gc_addr: int
    name: str        # header identifier ("" for the GC name)
    use: str


@dataclass(frozen=True)
class Resolved:
    want: Want
    symbol: Symbol | None   # GC symbol that contains the address
    entry: Entry | None     # pair of that symbol
    offset: int             # gc_addr - symbol start

    @property
    def status(self) -> str:
        if self.symbol is None:
            return "no GC symbol"
        if self.entry is None:
            return "unpaired"
        return "inside" if self.offset else "paired"


# --- Inputs -------------------------------------------------------------------

def rows(path: Path) -> list[list[str]]:
    """Tab-separated rows of a TSV, without comments and the header row."""
    out = []
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cols = line.split("\t")
        if cols[0].startswith("0x"):
            out.append(cols)
    return out


def function_tier(method: str, audit: str) -> str:
    verdict = audit.split(":")[0].strip()
    if method == "confirmed":
        return "confirmed"
    if method == "strings" or verdict == "supported":
        return "strong"
    if verdict == "partial":
        return "partial"
    return "unverified"


def build_entries(symbols: list[Symbol], out_dir: Path, confirmed_globals: Path) -> list[Entry]:
    """Every paired GC symbol, keyed by GC address and named from symbols.txt."""
    by_addr = {s.address: s for s in symbols}
    pc_sizes = {int(c[0], 16): int(c[1], 16) for c in rows(out_dir / "pc_functions.tsv") if len(c) > 1}

    def gc(addr: int, fallback: str) -> tuple[str, int]:
        sym = by_addr.get(addr)
        return (sym.name, sym.size) if sym else (fallback, 0)

    entries: dict[tuple[str, int], Entry] = {}
    for cols in rows(out_dir / "gc_pc_anchors.tsv"):
        if len(cols) < 4:
            continue
        kind = pc_gc_anchors.method(cols[3])
        if kind == "ambiguous":
            continue
        addr, pc = int(cols[0], 16), int(cols[2], 16)
        audit = cols[4] if len(cols) > 4 else ""
        name, size = gc(addr, cols[1])
        entries[("function", addr)] = Entry("function", name, addr, size, pc, pc_sizes.get(pc, 0),
                                            function_tier(kind, audit), kind, audit)
    for cols in rows(out_dir / "gc_pc_globals.tsv"):
        if len(cols) < 3:
            continue
        addr = int(cols[0], 16)
        name, size = gc(addr, cols[1])
        users = cols[3] if len(cols) > 3 else ""
        entries[("data", addr)] = Entry("data", name, addr, size, int(cols[2], 16), 0, "partial",
                                        "co-use", f"{users} paired users" if users else "")
    for cols in rows(confirmed_globals):
        if len(cols) < 3 or not cols[2].startswith("0x"):
            continue
        addr = int(cols[0], 16)
        name, size = gc(addr, cols[1])
        note = (cols[3] if len(cols) > 3 else "") or (cols[4] if len(cols) > 4 else "")
        entries[("data", addr)] = Entry("data", name, addr, size, int(cols[2], 16), 0, "confirmed",
                                        "confirmed", note)
    return sorted(entries.values(), key=lambda e: (e.kind, e.gc_addr))


def load_wants(path: Path) -> list[Want]:
    wants = []
    for cols in rows(path):
        cols += [""] * (3 - len(cols))
        wants.append(Want(int(cols[0], 16), cols[1].strip(), cols[2].strip()))
    return wants


def resolve(wants: list[Want], symbols: list[Symbol], entries: list[Entry]) -> list[Resolved]:
    """Map each wanted address to its containing GC symbol and that symbol's pair."""
    ordered = sorted(symbols, key=lambda s: s.address)
    starts = [s.address for s in ordered]
    pairs = {e.gc_addr: e for e in entries}
    out = []
    for want in wants:
        i = bisect.bisect_right(starts, want.gc_addr) - 1
        # A label inside a function can follow its start; take the nearest symbol that covers it.
        sym = next((ordered[j] for j in range(i, max(i - 8, -1), -1)
                    if ordered[j].address <= want.gc_addr < ordered[j].address + max(ordered[j].size, 1)), None)
        entry = pairs.get(sym.address) if sym else None
        out.append(Resolved(want, sym, entry, want.gc_addr - sym.address if sym else 0))
    return out


def pe_layout(data: bytes) -> tuple[int, list[tuple[str, int, int]]]:
    """(image base, [(name, VA, virtual size)]) of a PE32 image."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise SystemExit("not a PE file")
    count, = struct.unpack_from("<H", data, pe + 6)
    opt_size, = struct.unpack_from("<H", data, pe + 20)
    base, = struct.unpack_from("<I", data, pe + 24 + 28)
    sections = []
    for i in range(count):
        entry = pe + 24 + opt_size + 40 * i
        name = data[entry:entry + 8].rstrip(b"\0").decode("ascii", "replace")
        vsize, rva = struct.unpack_from("<II", data, entry + 8)
        sections.append((name, base + rva, vsize))
    return base, sections


# --- Outputs ------------------------------------------------------------------

def export_tsv(entries: list[Entry]) -> str:
    lines = [
        "# Generated by tools/pc_jp_symbols.py: GC symbols at pc_jp_retail (Japanese 1.0 PC exe,"
        f" sha256 {pc_gc_anchors.PC_JP_SHA256}).",
        "# tier: confirmed > strong > partial > unverified (docs/research.md#pc-symbol-map)."
        " pc_size is the x86 extent to the next start (functions only).",
        "kind\tname\tgc_addr\tgc_size\tpc_addr\tpc_size\ttier\tmethod\taudit",
    ]
    for e in entries:
        lines.append(f"{e.kind}\t{e.name}\t0x{e.gc_addr:08X}\t0x{e.gc_size:X}\t0x{e.pc_addr:08X}"
                     f"\t{f'0x{e.pc_size:X}' if e.pc_size else ''}\t{e.tier}\t{e.method}\t{e.audit}")
    return "\n".join(lines) + "\n"


def tier_counts(entries: list[Entry]) -> str:
    lines = []
    for kind in ("function", "data"):
        counts = Counter(e.tier for e in entries if e.kind == kind)
        lines.append(f"{kind}: {sum(counts.values())} paired ("
                     + ", ".join(f"{counts[t]} {t}" for t in TIERS) + ")")
    return "\n".join(lines)


def coverage_report(resolved: list[Resolved], min_tier: str) -> str:
    rank = TIERS.index(min_tier)
    lines = ["gc_addr\tgc_symbol\tstatus\tpc_addr\ttier\tmethod\tuse"]
    counts = Counter()
    for r in resolved:
        sym = f"{r.symbol.name}+0x{r.offset:X}" if r.symbol and r.offset else (r.symbol.name if r.symbol else "")
        e = r.entry
        status = r.status
        if e and status == "paired" and TIERS.index(e.tier) > rank:
            status = f"below {min_tier}"
        counts[status] += 1
        lines.append(f"0x{r.want.gc_addr:08X}\t{sym}\t{status}\t{f'0x{e.pc_addr:08X}' if e else ''}"
                     f"\t{e.tier if e else ''}\t{e.method if e else ''}\t{r.want.use}")
    lines.append("")
    lines.append(f"{len(resolved)} wanted: " + ", ".join(f"{n} {s}" for s, n in counts.most_common()))
    lines.append("`inside` rows are patch sites in a paired function: find the x86 site by reading the pair.")
    return "\n".join(lines)


def header_text(resolved: list[Resolved], min_tier: str, exe_sha: str, image_base: int,
                sections: list[tuple[str, int, int]], namespace: str) -> tuple[str, list[str]]:
    """The header and the wanted addresses it could not include, with reasons."""
    rank = TIERS.index(min_tier)
    missing, body, seen = [], [], set()
    for r in resolved:
        label = f"0x{r.want.gc_addr:08X}"
        if r.status != "paired":
            where = f" ({r.symbol.name}+0x{r.offset:X})" if r.status == "inside" else ""
            missing.append(f"{label}{where}: {r.status}")
            continue
        e = r.entry
        if TIERS.index(e.tier) > rank:
            missing.append(f"{label} ({e.name}): {e.tier}, below {min_tier}")
            continue
        name = r.want.name or e.name
        if not IDENT_RE.match(name) or name in seen:
            missing.append(f"{label}: name `{name}` is not a unique C++ identifier")
            continue
        seen.add(name)
        body.append(f"inline constexpr std::uintptr_t {name} = 0x{e.pc_addr:08x};"
                    f"  // {e.kind} GC {e.name} 0x{e.gc_addr:08X}, {e.tier} ({e.method})")
        if e.pc_size:
            body.append(f"inline constexpr std::uint32_t {name}Size = 0x{e.pc_size:x};"
                        "  // upper bound: extent to the next x86 function")
    lines = [
        "// Generated by lsw1-decomp tools/pc_jp_symbols.py. Do not edit.",
        f"// Executable: LegoStarwars.exe (Japanese 1.0 PC) SHA-256 {exe_sha}",
        f"// Minimum tier: {min_tier}. Field offsets do not carry from GC; read them from x86.",
        "#pragma once",
        "#include <cstdint>",
        "",
        f"namespace {namespace} {{",
        "",
        f'inline constexpr const char *ExeSha256 = "{exe_sha}";',
        f"inline constexpr std::uintptr_t ImageBase = 0x{image_base:08x};",
        "",
        "struct Section {",
        "    const char *name;",
        "    std::uintptr_t address;",
        "    std::uint32_t size;",
        "};",
        "inline constexpr Section Sections[] = {",
        *(f'    {{"{n}", 0x{va:08x}, 0x{size:08x}}},' for n, va, size in sections),
        "};",
        "",
        *body,
        "",
        f"}}  // namespace {namespace}",
    ]
    return "\n".join(lines) + "\n", missing


# --- Main ---------------------------------------------------------------------

def load(exe: Path | None, refresh: bool) -> list[Entry]:
    if exe is not None and refresh:
        problem = pc_gc_anchors.ensure_tables(exe)
        if problem:
            raise SystemExit(problem)
    if not (pc_gc_anchors.OUT_DIR / "gc_pc_anchors.tsv").exists():
        raise SystemExit("no build/pc_analysis/gc_pc_anchors.tsv and no pc_jp_retail exe to generate it"
                         " (see docs/research.md#pc-builds)")
    return build_entries(parse_symbols(SYMBOLS), pc_gc_anchors.OUT_DIR, GLOBALS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", nargs="?", default="export", choices=("export", "coverage", "header"))
    parser.add_argument("--exe", type=Path, help="pc_jp_retail LegoStarwars.exe (default: orig/pc/jpn/retail)")
    parser.add_argument("--want", type=Path, help=f"wanted addresses (default for header: {WANTED.relative_to(ROOT)})")
    parser.add_argument("--min-tier", choices=TIERS, default="strong")
    parser.add_argument("--out", type=Path, help="header path (default: stdout)")
    parser.add_argument("--namespace", default="lsw1::pc")
    parser.add_argument("--allow-missing", action="store_true", help="write the header even if wanted rows are left out")
    args = parser.parse_args()

    exe = args.exe or pc_gc_anchors.find_exe()
    entries = load(exe, refresh=True)

    if args.command == "export":
        out = pc_gc_anchors.OUT_DIR / "pc_jp_symbols.tsv"
        pc_gc_anchors.write_atomic(out, export_tsv(entries))
        print(f"wrote {out.relative_to(ROOT)}")
        print(tier_counts(entries))
        return

    symbols = parse_symbols(SYMBOLS)
    if args.command == "coverage":
        print(tier_counts(entries))
        if args.want:
            print()
            print(coverage_report(resolve(load_wants(args.want), symbols, entries), args.min_tier))
        return

    if exe is None:
        raise SystemExit("header needs the pc_jp_retail exe for its sections (--exe)")
    data = exe.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha != pc_gc_anchors.PC_JP_SHA256:
        raise SystemExit(f"{exe} is not stock pc_jp_retail (sha256 {sha}); pairs are for {pc_gc_anchors.PC_JP_SHA256}")
    base, sections = pe_layout(data)
    resolved = resolve(load_wants(args.want or WANTED), symbols, entries)
    text, missing = header_text(resolved, args.min_tier, sha, base, sections, args.namespace)
    if missing:
        print(f"{len(missing)} wanted addresses left out:", file=sys.stderr)
        for line in missing:
            print(f"  {line}", file=sys.stderr)
        if not args.allow_missing:
            raise SystemExit("not written (pass --allow-missing to write the rest)")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        pc_gc_anchors.write_atomic(args.out, text)
        print(f"wrote {args.out} ({len(resolved) - len(missing)} of {len(resolved)} wanted)")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
