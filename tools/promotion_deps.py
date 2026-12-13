#!/usr/bin/env python3
"""Rank split units by uncounted bytes and show the remaining promotion checks.

    python3 tools/promotion_deps.py
    python3 tools/promotion_deps.py --unit auto/game/main --json

Use a current retail build. This read-only diagnostic never promotes a unit.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dol_compare
import plan
import rodata_layout
import strict_gap
import target_scores
import target_yield
import verify_fn as vf
import verify_unit

BUILD = plan.REPORT.parent


def dependencies(unit, scores, strict, definitions):
    """Count unmatched functions (including strict-only) and whole uncredited data sections once."""
    name = unit["name"].removeprefix("main/")
    row = dict(unit=name, linked=bool(unit.get("metadata", {}).get("complete")),
               functions=[], strict_only=[], data=[], blockers=[])
    for f in unit.get("functions", []):
        if f.get("fuzzy_match_percent") == 100:
            continue
        fn = f["name"]
        details = dict(name=fn, size=int(f["size"]), objdiff_percent=f.get("fuzzy_match_percent"))
        if fn in strict:
            details.update(ratio=1.0, ratio_source="strict", note=strict[fn])
            row["strict_only"].append(details)
        else:
            details.update(scores[fn].fields())
            details["state"] = "unmatched" if fn in definitions else "missing"
            row["functions"].append(details)
    for s in unit.get("sections", []):
        if s["name"] not in (".text", ".init") and s.get("fuzzy_match_percent") != 100:
            row["data"].append(dict(section=s["name"], size=int(s["size"]),
                                    objdiff_percent=s.get("fuzzy_match_percent")))
    left = sum(x["size"] for group in ("functions", "strict_only", "data") for x in row[group])
    m = unit.get("measures", {})
    done = sum(int(m.get("matched_" + k, 0)) for k in ("code", "data"))
    row.update(remaining_bytes=left, matched_bytes=done)
    return row


def ranking(rows):
    """List unlinked candidates first, then already linked units for reference."""
    return sorted(rows, key=lambda r: (r["linked"], r["remaining_bytes"], -r["matched_bytes"], r["unit"]))


class Build:
    """Share the two DOLs, symbol indexes and relocation survey across split units."""
    def __init__(self):
        self.splits = vf.SPLITS.read_text()
        self.dol = vf.load_dol(vf.DOL_PATH, [])
        self.symbols = vf.SymbolTable()
        self.linked = verify_unit.linked_symbol_addresses(vf.Elf(BUILD / "main.elf"))
        self.retail = dol_compare.parse_dol(vf.DOL_PATH.read_bytes())
        self.built = dol_compare.parse_dol((BUILD / "main.dol").read_bytes())
        self.diffs = None
        if dol_compare.layout(self.retail) == dol_compare.layout(self.built):
            self.diffs = dol_compare.diff_bytes(self.built, self.retail)
        self.pools = None

    def inspect(self, unit, scores, strict):
        name = unit["name"].removeprefix("main/")
        ranges = verify_unit.split_ranges(self.splits, name)
        source = vf.SRC_OBJ_DIR / f"{name}.o"
        mine = vf.Elf(source) if source.is_file() else None
        definitions = {s.name for s in mine.function_symbols()} if mine else set()
        row = dependencies(unit, scores, strict, definitions)
        blockers = row["blockers"]
        if not row["linked"]:
            blockers.append("source not linked, retail ranges pending")
        elif self.diffs is None:
            blockers.append("linked DOL layout differs from retail")
        elif self.built.data[:dol_compare.HEADER_SIZE] != self.retail.data[:dol_compare.HEADER_SIZE]:
            blockers.append("linked DOL header differs from retail")
        elif ranges:
            bad = dol_compare.check_ranges(self.built, self.retail, self.diffs, list(ranges.values()))
            if bad:
                blockers.append(f"{len(bad)} linked bytes differ, first at 0x{bad[0]:08X}")
        if not ranges:
            blockers.append("missing or invalid split ranges")
        elif not mine:
            blockers.append("source object missing, section and relocation proof pending")
        else:
            target = vf.Elf(vf.TARGET_OBJ_DIR / f"{name}.o")
            if verify_unit.prove_unit(target, mine, ranges, self.symbols, self.dol) is None:
                blockers.append(verify_unit.LAST_REFUSAL)
            if row["linked"]:
                refusal = verify_unit.check_linked_bss(ranges, mine, self.linked)
                if refusal:
                    blockers.append(refusal)
        if row["strict_only"]:
            self.pool_notes(row)
        return row

    def pool_notes(self, row):
        if self.pools is None:
            self.pools = rodata_layout.Dol()
        layout = rodata_layout.unit_layout(row["unit"], self.pools)
        offsets = {f["function"]: f for f in layout.get("functions", [])}
        for f in row["strict_only"]:
            refs = offsets.get(f["name"])
            if refs and not refs["aligned"]:
                f["note"] = ".rodata offsets differ"
                f["offsets"] = refs
            elif not f["note"]:
                f["note"] = "check symbol aliases and relocations"
                if layout.get("error"):
                    f["note"] += ", " + layout["error"]


def print_rows(rows):
    print("Unit  |  remaining B  |  counted B  |  source link and blockers")
    for row in rows:
        status = "linked" if row["linked"] else "pending"
        print(f"{row['unit']}  |  {row['remaining_bytes']:,}  |  {row['matched_bytes']:,}  |  {status}")
        for f in row["functions"]:
            ratio = "-" if f["ratio"] is None else f"{f['ratio']:.1%} ({f['ratio_source']})"
            print(f"  {f['state']} {f['name']}  {f['size']} B  {ratio}")
        for f in row["strict_only"]:
            print(f"  strict-only {f['name']}  {f['size']} B  {f['note']}")
        for d in row["data"]:
            print(f"  uncounted {d['section']}  {d['size']} B")
        for blocker in row["blockers"]:
            print(f"  {blocker}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--unit", help="split path without extension")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        report = plan.load_report()
        units = {u["name"].removeprefix("main/"): u for u in report["units"]}
        splits = dol_compare.parse_splits(vf.SPLITS.read_text())
        names = [path.rsplit(".", 1)[0] for path in splits]
        if args.unit:
            if args.unit not in names:
                ap.error(f"unknown split unit {args.unit}")
            names = [args.unit]
        missing = set(names) - units.keys()
        if missing:
            ap.error(f"report lacks split units {sorted(missing)}")
        subset = {"units": [units[n] for n in names]}
        strict = strict_gap.verified(plan.REPORT, subset, min_percent=0)
        notes = {n: strict_gap.verified.notes.get(n) for n in strict}
        scores = target_scores.load_scores(subset, target_yield.sessions({}))
        build = Build()
        rows = ranking([build.inspect(u, scores, notes) for u in subset["units"]])
    except (plan.PlanError, vf.ToolError, OSError, ValueError, struct.error) as exc:
        ap.error(f"{exc} (run tools/build-quiet)")
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print_rows(rows)


if __name__ == "__main__":
    main()
