#!/usr/bin/env python3
"""Diagnose PowerPC differences from verify_fn. No classification proves a match."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import json
from pathlib import Path
import tempfile


_MEMORY = """lwz lwzu lbz lbzu stw stwu stb stbu lhz lhzu lha lhau sth sthu lmw stmw
             lfs lfsu lfd lfdu stfs stfsu stfd stfdu""".split()
_INDEXED = {23: "lwzx", 55: "lwzux", 87: "lbzx", 119: "lbzux", 151: "stwx",
            183: "stwux", 215: "stbx", 247: "stbux", 279: "lhzx", 311: "lhzux",
            343: "lhax", 375: "lhaux", 407: "sthx", 439: "sthux", 535: "lfsx",
            567: "lfsux", 599: "lfdx", 631: "lfdux", 663: "stfsx", 695: "stfsux",
            727: "stfdx", 759: "stfdux"}
_ARITH = {8: "subfc", 10: "addc", 11: "mulhwu", 40: "subf", 75: "mulhw",
          104: "neg", 136: "subfe", 138: "adde", 200: "subfze", 202: "addze",
          232: "subfme", 234: "addme", 235: "mullw", 266: "add", 459: "divwu", 491: "divw"}
_LOGIC = {24: "slw", 26: "cntlzw", 28: "and", 60: "andc", 124: "nor", 284: "eqv",
          316: "xor", 412: "orc", 444: "or", 476: "nand", 536: "srw", 792: "sraw",
          824: "srawi", 922: "extsh", 954: "extsb"}
_CR = {33: "crnor", 129: "crandc", 193: "crxor", 225: "crnand", 257: "crand",
       289: "creqv", 417: "crorc", 449: "cror"}
_FLOAT = {18: "fdiv", 20: "fsub", 21: "fadd", 23: "fsel", 24: "fres", 25: "fmul",
          26: "frsqrte", 28: "fmsub", 29: "fmadd", 30: "fnmsub", 31: "fnmadd"}
_UNARY = {12: "frsp", 14: "fctiw", 15: "fctiwz", 40: "fneg", 72: "fmr",
          136: "fnabs", 264: "fabs"}


@dataclass(frozen=True)
class Decoded:
    mnemonic: str
    regs: tuple[str, ...] = ()
    imm: tuple[int, ...] = ()
    rc: bool = False
    bo: int | None = None
    bi: int | None = None
    target: int | None = None
    ref: tuple | None = None

    @property
    def key(self):
        """Ignore allocation but retain operand banks, constants and relocation identity."""
        return (self.mnemonic, tuple(r.rstrip("0123456789") for r in self.regs),
                self.imm, self.rc, self.bo, self.bi, self.ref)

    def __str__(self):
        args = list(self.regs)
        if self.target is not None:
            if self.mnemonic.startswith("bc"):
                args.extend((str(self.bo), str(self.bi)))
            elif self.bi and self.bi >= 4:
                args.append(f"cr{self.bi // 4}")
            if not self.ref:
                args.append(f"{self.target:#x}")
        elif self.mnemonic in _MEMORY:
            args[1] = f"{self.imm[0]}({args[1]})"
        elif self.mnemonic == ".word":
            args.append(f"0x{self.imm[0]:08x}")
        else:
            args.extend(map(str, self.imm))
        if self.ref:
            kind, name, addend, section = self.ref
            args.append(f"[reloc {kind} {'section ' if section else ''}{name}{addend:+#x}]")
        return (self.mnemonic + ("." if self.rc else "") + " " + ", ".join(args)).rstrip()


def _signed(x, bits):
    return x - ((x >> (bits - 1)) << bits)


def decode(word: int, pc: int = 0) -> Decoded:
    """Decode one Gekko word. pc and branch targets are byte offsets."""
    op, xo = word >> 26, (word >> 1) & 1023
    d, a, b, c = ((word >> shift) & 31 for shift in (21, 16, 11, 6))
    rd, ra, rb = f"r{d}", f"r{a}", f"r{b}"
    fd, fa, fb, fc = f"f{d}", f"f{a}", f"f{b}", f"f{c}"
    u, rc = word & 65535, bool(word & 1)
    s = _signed(u, 16)
    cr = (f"cr{d >> 2}",) if d >> 2 else ()
    if 32 <= op <= 55 or (op == 31 and xo in _INDEXED):
        name = _INDEXED[xo] if op == 31 else _MEMORY[op - 32]
        regs = (fd if name.startswith(("lf", "stf")) else rd, ra)
        return Decoded(name, regs + (rb,)) if op == 31 else Decoded(name, regs, (s,))
    if op in (10, 11):
        return Decoded("cmpwi" if op == 11 else "cmplwi", cr + (ra,), (s if op == 11 else u,))
    if op in (7, 8, 12, 13, 14, 15):
        if not a and op in (14, 15):
            return Decoded("li" if op == 14 else "lis", (rd,), (s,))
        name = {7: "mulli", 8: "subfic", 12: "addic", 13: "addic", 14: "addi", 15: "addis"}[op]
        return Decoded(name, (rd, ra), (s,), op == 13)
    if word == 0x60000000:
        return Decoded("nop")
    if 24 <= op <= 29:
        name = ("ori", "oris", "xori", "xoris", "andi", "andis")[op - 24]
        return Decoded(name, (ra, rd), (u,), op >= 28)
    if op in (20, 21, 23):
        end = (word >> 1) & 31
        if op == 23:
            return Decoded("rlwnm", (ra, rd, rb), (c, end), rc)
        if op == 21:
            if not b and end == 31:
                return Decoded("clrlwi", (ra, rd), (c,), rc)
            if not c and end == 31 - b:
                return Decoded("slwi", (ra, rd), (b,), rc)
            if end == 31 and c == 32 - b:
                return Decoded("srwi", (ra, rd), (c,), rc)
        return Decoded("rlwinm" if op == 21 else "rlwimi", (ra, rd), (b, c, end), rc)
    if op in (16, 18) or (op == 19 and xo in (16, 528)):
        link = "l" if rc else ""
        if op == 19:
            suffix = "lr" if xo == 16 else "ctr"
            if d == 20 and not a:
                return Decoded("b" + suffix + link, bo=d, bi=a)
            return Decoded("bc" + suffix + link, imm=(d, a), bo=d, bi=a)
        absolute = bool(word & 2)
        disp = _signed(word & (0xfffc if op == 16 else 0x3fffffc), 16 if op == 16 else 26)
        dest = disp if absolute else pc + disp
        suffix = link + ("a" if absolute else "")
        if op == 18:
            return Decoded("b" + suffix, imm=(disp,), target=dest)
        cond = {12: ("lt", "gt", "eq", "so"), 4: ("ge", "le", "ne", "ns")}
        alias = cond[d & ~1][a % 4] if d & ~1 in cond else "c"
        return Decoded("b" + alias + suffix, imm=(disp,), bo=d, bi=a, target=dest)
    if op == 19 and xo in _CR:
        if d == a == b and xo in (193, 289):
            return Decoded("crclr" if xo == 193 else "crset", (f"crb{d}",))
        return Decoded(_CR[xo], (f"crb{d}", f"crb{a}", f"crb{b}"))
    if op == 31:
        if xo in (0, 32):
            return Decoded("cmplw" if xo else "cmpw", cr + (ra, rb))
        if xo in (339, 467):
            spr = a + (b << 5)
            prefix = "mf" if xo == 339 else "mt"
            if spr in (1, 8, 9):
                return Decoded(prefix + {1: "xer", 8: "lr", 9: "ctr"}[spr], (rd,))
        if xo == 19:
            return Decoded("mfcr", (rd,))
        if xo == 144:
            return Decoded("mtcrf", (rd,), ((word >> 12) & 255,))
        if xo in _ARITH:
            regs = (rd, ra) if xo in (104, 200, 202, 232, 234) else (rd, ra, rb)
            return Decoded(_ARITH[xo], regs, rc=rc)
        if xo in _LOGIC:
            if xo == 444 and d == b:
                return Decoded("mr", (ra, rd), rc=rc)
            if xo == 824:
                return Decoded("srawi", (ra, rd), (b,), rc)
            regs = (ra, rd) if xo in (26, 922, 954) else (ra, rd, rb)
            return Decoded(_LOGIC[xo], regs, rc=rc)
    if op == 63 and xo in (0, 32):
        return Decoded("fcmpo" if xo else "fcmpu", cr + (fa, fb))
    if op == 63 and xo in _UNARY:
        return Decoded(_UNARY[xo], (fd, fb), rc=rc)
    if op in (59, 63) and xo & 31 in _FLOAT:
        fn = xo & 31
        if fn in (24, 26):
            return Decoded(_FLOAT[fn], (fd, fb), rc=rc)
        regs = (fd, fa, fc, fb) if fn in (23, 28, 29, 30, 31) else (fd, fa, fc if fn == 25 else fb)
        return Decoded(_FLOAT[fn] + ("s" if op == 59 else ""), regs, rc=rc)
    return Decoded(".word", imm=(word,))


def _stream(func):
    result = []
    for i, insn in enumerate(func.insns):
        decoded = decode(insn.word & ~insn.mask, i * 4)
        r = insn.ref
        if r is not None:
            decoded = replace(decoded, ref=(r.rtype, r.name, r.addend, r.is_section))
        result.append(decoded)
    return result


_COPIES = {"mr", "fmr"}
_EXTEND = {"extsb", "extsh", "clrlwi"}
_COMMUTATIVE = {"add", "addc", "adde", "mullw", "mulhw", "mulhwu", "and", "or",
                "xor", "nand", "nor", "eqv", "fadd", "fadds", "fmul", "fmuls"}
_ARGUMENTS = {f"r{i}" for i in range(3, 11)} | {f"f{i}" for i in range(1, 9)}
_RETURNS = {"r3", "f1"}
_CALL = {"bl", "bla", "bctrl", "blrl"}


def _width(x, y):
    names = {x.mnemonic, y.mnemonic}
    if names <= _EXTEND:
        return True
    if names == {"cmpwi", "cmplwi"}:
        return x.imm[0] & 65535 == y.imm[0] & 65535
    if x.imm != y.imm:
        return False
    if names in ({"cmpw", "cmplw"}, {"srawi", "srwi"}):
        return True
    return any(names <= {op + suffix for op in ("lbz", "lhz", "lha", "lwz")}
               for suffix in ("", "u", "x", "ux"))


def _swapped(x, y):
    return (x.key == y.key and len(x.regs) >= 2 and x.regs != y.regs
            and x.regs[:-2] == y.regs[:-2] and x.regs[-2:] == y.regs[-2:][::-1])


def _compare_swap(a, b):
    if len(a) != 2 or len(b) != 2 or not _swapped(a[0], b[0]):
        return False
    if a[0].mnemonic not in ("cmpw", "cmplw", "fcmpu", "fcmpo"):
        return False
    x, y = a[1], b[1]
    field = int(a[0].regs[0][2:]) if len(a[0].regs) == 3 else 0
    return (x.bi is not None and y.bi is not None and x.bi // 4 == y.bi // 4 == field
            and x.target is not None and x.imm == y.imm and x.ref == y.ref
            and (x.bo, y.bo) in ((4, 4), (12, 12), (4, 12), (12, 4))
            and (x.bi % 4, y.bi % 4) in ((0, 1), (1, 0)))


def _writes(insn):
    if (insn.regs and not insn.mnemonic.startswith(("st", "mt", "cmp", "fcmp", "cr"))):
        return insn.regs[0]
    return None


def _abi(seq, start, end, other):
    """Look for live argument definitions or use of a call result at the boundary."""
    live = {dest for x in seq[start:end] if (dest := _writes(x))}
    for x in seq[end:end + 4]:
        if x.mnemonic in _CALL:
            return bool(live & _ARGUMENTS)
        if x.mnemonic == "blr":
            return bool(live & _RETURNS)
        if x.target is not None or x.bo is not None:
            break
        live.discard(_writes(x))
    if start and seq[start - 1].mnemonic in _CALL:
        def inputs(x):
            return x.regs[1:] if _writes(x) else x.regs

        uses = inputs(seq[start])
        return bool(_RETURNS.intersection(uses)) and (not other or uses != inputs(other[0]))
    return False


def _diagnose(a, b, kinds, edits, abi):
    """Prefer specific signatures over their generic register/immediate effects."""
    if "data" in kinds:
        return _unknown("referenced bytes differ, inspect the verifier's data evidence")
    if "mapped" in kinds:
        return _unknown("unverified reference mapping")
    if kinds == {"reloc"}:
        return "reloc", "high", "identical masked code with different relocation operands"
    if any(x.mnemonic == ".word" for x in a + b):
        return _unknown("unsupported instruction in the window")

    left, right = [x.key for x in a], [x.key for x in b]
    if left != right and Counter(left) == Counter(right):
        return "scheduling", "high", "same operations, constants and references in a different order"
    if _compare_swap(a, b):
        return "operand-order", "high", "reversed compare inputs and branch relation"

    # SequenceMatcher can align a renamed register even when the strict
    # alignment pairs an inserted copy with a completely different opcode.
    extra = []
    for tag, i, j, k, l in edits:
        if tag != "equal":
            extra.extend(a[i:j] + b[k:l])
    if (len(a) != len(b) and any(x.mnemonic == "b" for x in extra)
            and all(x.target is not None and x.mnemonic not in _CALL for x in extra)):
        return "branch-shape", "high", "unconditional jump inserted or removed"
    if len(extra) == abs(len(a) - len(b)) and extra:
        names = {x.mnemonic for x in extra}
        if names <= _COPIES and not any(x.rc for x in extra):
            return "copy", "high", "only register moves inserted or removed after renaming"
        if names <= _EXTEND:
            return "width-signedness", "medium", "extension or mask inserted or removed"
        if abi and all(_writes(x) in _ARGUMENTS for x in extra):
            return "abi", "medium", "extra argument or result setup at a call boundary"
    if len(a) != len(b):
        return _unknown("unexplained insertion or deletion")
    if left == right and a != b and Counter(a) == Counter(b):
        return _unknown("both scheduling and register allocation explain this permutation")

    # Require the diagnosis to explain every changed pair.
    causes = set()
    for x, y in zip(a, b):
        if x == y:
            continue
        if x.ref != y.ref:
            if replace(x, ref=y.ref) != y:
                return _unknown("both instruction and relocation operands changed")
            causes.add("reloc")
        elif x.rc != y.rc:
            return _unknown("condition register update changed")
        elif x.key == y.key:
            if x.mnemonic in _COMMUTATIVE and _swapped(x, y):
                causes.add("operand-order")
            elif x.regs != y.regs:
                causes.add("register")
        elif x.target is not None and y.target is not None:
            causes.add("branch-shape")
        elif x.mnemonic != y.mnemonic and _width(x, y):
            causes.add("width-signedness")
        elif x.mnemonic == y.mnemonic and x.regs == y.regs and x.imm != y.imm:
            if x.mnemonic in _MEMORY + ["addi"] and x.regs[1] == "r1":
                causes.add("stack")
            else:
                causes.add("constant")
        else:
            return _unknown("no supported explanation for the opcode or operand changes")
    if causes == {"register"} and abi:
        return "abi", "medium", "argument or return register use differs at a call boundary"
    if len(causes) != 1:
        return _unknown("mixed evidence for " + ", ".join(sorted(causes)) if causes
                        else "no decoded operand difference")
    cause = causes.pop()
    reasons = {
        "stack": "r1-relative displacement or frame size changed",
        "constant": "same operation and registers with a different immediate",
        "register": "only register numbers differ, check allocation and live ranges",
        "width-signedness": "different load, extension, comparison or shift width/sign",
        "branch-shape": "branch encoding or displacement changed, check block layout",
        "operand-order": "commutative inputs reversed",
        "reloc": "relocation operands differ",
    }
    return cause, "medium" if cause == "register" else "high", reasons[cause]


def _unknown(reason):
    return "semantic-unknown", "low", reason


def _rows(report, target, mine):
    # verify_fn records a mapping *before* its later data check. A verified
    # mapping counts as exact. An unresolved mapping is evidence of uncertainty.
    mappings = dict(getattr(report, "mappings", ()))
    rows = []
    for i, j, kind, detail in report.rows:
        if kind == "mapped" and mappings:
            a, b = target.insns[i].ref, mine.insns[j].ref
            # Comparer._bind spells the target addend explicitly for local data.
            dest = f"{a.name}{a.addend:+#x}" if b.loc and not b.loc_is_code else a.describe(False)
            detail = mappings.get(f"{b.describe(False)} -> {dest}", detail)
            if detail.startswith("verified"):
                kind = "ok"
        rows.append((i, j, kind, detail))
    if not any(kind == "data" for _, _, kind, _ in rows):
        rows.extend((None, None, "data", diff.detail)
                    for diff in getattr(report, "diffs", ()) if diff.kind == "data")
    return rows


def _ranges(rows, t, m):
    """Group strict runs, reuniting the two ends of a move across exact rows."""
    spans = []
    for pos, (_, _, kind, _) in enumerate(rows):
        if kind == "ok":
            continue
        if spans and spans[-1][1] == pos and kind != "data":
            spans[-1][1] += 1
        else:
            spans.append([pos, pos + 1])
    # A move becomes one insertion and one deletion in the strict diff.
    # Close the gap only if the normalized instructions balance too.
    n = 0
    while n < len(spans):
        start, end = spans[n]
        delta = Counter()
        # Bound lookahead on badly diverged functions. A long run of exact
        # instructions between a deletion and insertion costs no extra spans.
        for k in range(n, min(n + 16, len(spans))):
            lo, hi = spans[k]
            if rows[lo][2] == "data":
                break
            delta.update(t[i].key for i, _, _, _ in rows[lo:hi] if i is not None)
            delta.subtract(m[j].key for _, j, _, _ in rows[lo:hi] if j is not None)
            if not sum(delta.values()):
                if not any(delta.values()):
                    end, n = hi, k
                break
        yield start, end
        n += 1


def classify_functions(report, target, mine) -> dict:
    """Explain strict verifier rows. Window bounds are half-open instruction indices."""
    t, m = _stream(target), _stream(mine)
    rows = _rows(report, target, mine)

    def describe(row):
        i, j, kind, detail = row
        return dict(index_t=i, index_m=j, kind=kind, detail=detail,
                    target=str(t[i]) if i is not None else None,
                    mine=str(m[j]) if j is not None else None)

    # Prefix counts give an insertion a useful zero-length range on the
    # missing side, while first_divergence retains the verifier's null index.
    bounds = [(0, 0)]
    for i, j, _, _ in rows:
        x, y = bounds[-1]
        bounds.append((x + (i is not None), y + (j is not None)))

    windows = []
    for start, end in _ranges(rows, t, m):
        i, j = bounds[start]
        p, q = bounds[end]
        a, b = t[i:p], m[j:q]
        # Inside a move, keep verifier-proved aliases as equal anchors.
        for ti, mi, kind, _ in rows[start:end]:
            if kind == "ok":
                b[mi - j] = t[ti]
        kinds = {row[2] for row in rows[start:end]} - {"ok"}
        edits = SequenceMatcher(None, [x.key for x in a], [x.key for x in b],
                                autojunk=False).get_opcodes()
        abi = (i < p and _abi(t, i, p, b)) or (j < q and _abi(m, j, q, a))
        label, confidence, reason = _diagnose(a, b, kinds, edits, abi)
        windows.append({
            "start_t": i, "end_t": p, "start_m": j, "end_m": q,
            "class": label, "confidence": confidence, "reason": reason,
            "abstain": label == "semantic-unknown",
            "evidence": [describe(r) for r in rows[start:end] if r[2] != "ok"],
            "context": [describe(r) for r in rows[max(0, start - 2):end + 2]],
            "alignment": [(tag, i + u, i + v, j + w, j + z) for tag, u, v, w, z in edits],
        })
    result = {"class": "semantic-unknown", "confidence": "low", "abstain": True,
              "reason": "no divergence reported", "first_divergence": None,
              "windows": windows, "summary": dict(Counter(w["class"] for w in windows))}
    if windows:
        result.update({key: windows[0][key] for key in ("class", "confidence", "abstain", "reason")})
        result["first_divergence"] = windows[0]["evidence"][0]
    return result


def format_text(result) -> str:
    """Compact display for the CLI and scorer."""
    first = result["first_divergence"]
    if not first:
        return "No divergence reported. Use verify_fn --strict-symbols for acceptance."

    def side(row, index, name):
        return f"{name}[{row[index]}] {row[name]}" if row[index] is not None else f"{name} —"

    def pair(row):
        return f"{side(row, 'index_t', 'target')} vs {side(row, 'index_m', 'mine')}"

    lines = [pair(first), f"{result['class']} ({result['confidence']})"
             + (" — abstain" if result["abstain"] else "") + f" — {result['reason']}"]
    evidence = result["windows"][0]["evidence"]
    if len(evidence) > 1:
        lines.append(pair(evidence[-1]))
    elif first["kind"] in ("mapped", "reloc", "data") and first["detail"]:
        lines.append(first["detail"])
    return "\n".join(lines)


def main(argv=None):
    import score_fn
    import verify_fn as vf

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("source", type=Path)
    parser.add_argument("--body", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    source = args.source.resolve()
    unit = score_fn.unit_mw_settings(source)
    compiler = "sdk" if unit else score_fn.default_compiler(source)
    if unit:
        score_fn.MW_VERSION, score_fn.MW_FLAGS = unit
    if score_fn.missing_toolchain(compiler):
        parser.error("missing toolchain, run bash tools/bootstrap.sh")
    if compiler == "sn":
        score_fn.SN_UNIT_FLAGS = score_fn.unit_prodg_flags(source)
    try:
        with tempfile.TemporaryDirectory(prefix="mismatch_") as tmp:
            obj = Path(tmp) / "candidate.o"
            if args.body:
                text = score_fn.splice_body(source.read_text(), args.name, args.body.read_text())
                source = Path(tmp) / source.name
                source.write_text(text)
            error = score_fn.compile_source(source, obj, compiler, [])
            if error:
                parser.error(error)
            opts = argparse.Namespace(name=args.name, compiled_symbol=None, object=obj,
                                      unit=None, target_object=None, no_dol=False, dol=None, quiet=True)
            report, target, mine, *_ = vf.verify(opts)
    except vf.VERIFY_ERRORS as exc:
        parser.error(str(exc))
    result = classify_functions(report, target, mine)
    print(json.dumps(result, indent=2) if args.json else format_text(result))


if __name__ == "__main__":
    main()
