#!/usr/bin/env python3
"""Bounded source rewrites keyed by the mismatch class of a candidate's first windows.

`diagnose` compiles a full-unit candidate once with ProDG `-gstabs` (which leaves the
instruction stream unchanged), verifies it, classifies the windows with
`mismatch_classify.py` and maps the candidate-side instructions of each window to
lines of the main source file. `candidates` then yields deterministic rewrites that
touch only those lines, their neighbours or the locals used on them:

| Class | Rules |
|---|---|
| scheduling | swap adjacent statements, move a statement two or three places, flatten a nested block, split an initializer, swap declarations, swap commutative operands |
| register, copy | swap declarations, inline a single-use temporary, flatten a block, split an initializer, flip signedness, swap statements and operands |
| width-signedness | flip signedness of locals and parameters, drop or add an `(s32)` cast |
| operand-order | swap commutative operands, mirror relations, swap statements |
| branch-shape | `!x` and `x == 0`, `if (x)` and `if (x != 0)`, swap statements |
| constant | `<< n` and `* 2^n`, `+ -k` and `- k` |
| stack | swap declarations |
| abi, reloc, semantic-unknown | none (recorded as no rule) |

Each rule yields at most RULE_CAP rewrites and a step at most STEP_CAP. Nothing here
scores, applies or accepts a candidate: the strict verifier decides, and the caller
records each rule's attempts, compiler calls, improvements and wins.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mismatch_classify
import score_fn
import verify_fn as vf
from pattern_library import stabs_lines
from variant_search import VariantError, find_function

ROOT = Path(__file__).resolve().parents[1]
RULE_CAP = 8
STEP_CAP = 32
WINDOWS = 2  # windows per diagnosis that pick lines and rules
CACHE_DIR = ROOT / "work" / "replay" / ".diagnose-cache"

RULES_BY_CLASS = {
    "scheduling": ("swap statements", "move statement", "flatten block", "split initializer",
                   "swap declarations", "swap operands"),
    "register": ("swap declarations", "inline temporary", "flatten block", "split initializer",
                 "flip sign", "swap statements", "swap operands"),
    "copy": ("inline temporary", "flatten block", "swap declarations", "swap statements"),
    "width-signedness": ("flip sign", "toggle cast"),
    "operand-order": ("swap operands", "mirror relation", "swap statements"),
    "branch-shape": ("not zero", "explicit zero test", "swap statements"),
    "constant": ("shift multiply", "negative add"),
    "stack": ("swap declarations",),
}

TYPE_WORDS = {"s8", "u8", "s16", "u16", "s32", "u32", "s64", "u64", "f32", "f64", "int",
              "char", "short", "long", "float", "double", "void", "struct", "union", "enum",
              "unsigned", "signed", "const", "volatile", "static", "register"}
SIGN_FLIP = {"s8": "u8", "u8": "s8", "s16": "u16", "u16": "s16", "s32": "u32", "u32": "s32"}
CONTROL = re.compile(r"^\s*(?:if|else|for|while|do|switch|case|default|return|break|continue|goto)\b")
STATEMENT = re.compile(r"^(\s+)[^{}\s][^{}]*;\s*$")
LOCAL = re.compile(r"^(\s+)((?:const |volatile |unsigned |signed )*)(\w+)(\s+\**)(\w+)\b")


@dataclass
class Diagnosis:
    """The classifier result for one candidate and the source lines its windows cover."""
    classes: list[str] = field(default_factory=list)
    lines: set[int] = field(default_factory=set)
    exact: int | None = None
    abstain: bool = True
    reason: str = ""
    cached: bool = False  # read from the diagnosis cache: no compiler call

    def as_dict(self):
        return dict(classes=self.classes, lines=sorted(self.lines), exact=self.exact,
                    abstain=self.abstain, reason=self.reason)


def _tool_hash() -> str:
    digest = hashlib.sha256()
    for name in ("class_rules.py", "mismatch_classify.py", "verify_fn.py", "pattern_library.py"):
        digest.update((Path(__file__).resolve().parent / name).read_bytes())
    return digest.hexdigest()[:16]


def diagnose(text: str, name: str, unit_source: Path, cache: Path | None = CACHE_DIR) -> Diagnosis:
    """One `-gstabs` compile, verify and classification of TEXT (a full unit).

    The cache key covers the function, the text, the unit path (include directory) and these
    tools, so a classifier or verifier change invalidates every entry."""
    key = hashlib.sha256("\0".join((name, text, str(unit_source), _tool_hash())).encode()).hexdigest()
    if cache is not None:
        hit = cache / f"{key}.json"
        if hit.is_file():
            data = json.loads(hit.read_text())
            return Diagnosis(data["classes"], set(data["lines"]), data["exact"],
                             data["abstain"], data["reason"], cached=True)
    result = _diagnose(text, name, unit_source)
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / f"{key}.json").write_text(json.dumps(result.as_dict()))
    return result


def _diagnose(text, name, unit_source):
    with tempfile.TemporaryDirectory(prefix="class_rules_") as tmp:
        src = Path(tmp) / unit_source.name
        src.write_text(text)
        obj = Path(tmp) / "gstabs.o"
        err = score_fn.compile_source(src, obj, "prodg", ["-I", str(unit_source.parent), "-gstabs"])
        if err:
            return Diagnosis(reason="compile error")
        asm = obj.with_suffix(".prodg.s")
        try:
            report, target, mine, *_ = vf.verify(argparse.Namespace(
                name=name, compiled_symbol=None, object=obj, unit=None, target_object=None,
                no_dol=False, dol=None, quiet=True, build=False, allow_stale=True))
        except (vf.ToolError, OSError, ValueError) as error:
            return Diagnosis(reason=f"verify failed: {error}")
        if target is None or mine is None:
            return Diagnosis(reason="no function pair")
        result = mismatch_classify.classify_functions(report, target, mine)
        records = stabs_lines(asm.read_text(errors="replace")).get(name) if asm.is_file() else None
    diag = Diagnosis(exact=report.exact_insns, reason=result.get("reason") or "")
    windows = [w for w in result.get("windows", []) if w.get("class") not in (None, "semantic-unknown")]
    diag.abstain = bool(result.get("abstain")) and not windows
    for window in windows[:WINDOWS]:
        if window["class"] not in diag.classes:
            diag.classes.append(window["class"])
        if not records or len(records) != len(mine.insns):
            continue  # the line map does not describe this instruction stream
        lo = max(0, window["start_m"] - 1)
        hi = min(len(records), max(window["end_m"], window["start_m"] + 1) + 1)
        for rec in records[lo:hi]:
            if rec and Path(rec[0].replace("\\", "/")).name == src.name and rec[1]:
                diag.lines.add(rec[1])
    return diag


def _is_declaration(line: str) -> bool:
    m = LOCAL.match(line)
    return bool(m) and (m[3] in TYPE_WORDS or m[3].endswith(("_s", "_t")) or bool(m[2]))


def _is_statement(line: str) -> bool:
    return bool(STATEMENT.match(line)) and not CONTROL.match(line) and not _is_declaration(line)


def _function_span(lines: list[str], line_no: int) -> tuple[int, int] | None:
    """0-based [start, end) of the top-level brace block containing 1-based LINE_NO."""
    depth, start = 0, None
    for i, text in enumerate(lines):
        for ch in text:
            if ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and start is not None:
                    if start <= line_no - 1 <= i:
                        return start, i + 1
                    start = None
    return None


def _join(lines):
    return "".join(lines)


def swap_statements(lines, window):
    for i in sorted(window):
        for a, b in ((i - 2, i - 1), (i - 1, i)):
            if 0 <= a and b < len(lines) and _is_statement(lines[a]) and _is_statement(lines[b]) \
                    and _indent(lines[a]) == _indent(lines[b]):
                out = lines.copy()
                out[a], out[b] = out[b], out[a]
                yield f"swap statements {a + 1}/{b + 1}", out


def move_statement(lines, window):
    for i in sorted(window):
        a = i - 1
        if not (0 <= a < len(lines)) or not _is_statement(lines[a]):
            continue
        for step in (-3, -2, 2, 3):
            lo, hi = sorted((a, a + step))
            if lo < 0 or hi >= len(lines):
                continue
            if not all(_is_statement(lines[k]) and _indent(lines[k]) == _indent(lines[a])
                       for k in range(lo, hi + 1)):
                continue
            out = lines.copy()
            moved = out.pop(a)
            out.insert(a + step, moved)
            yield f"move statement {a + 1} by {step:+d}", out


def _window_names(lines, window):
    names = set()
    for i in window:
        if 0 < i <= len(lines):
            names.update(re.findall(r"\b[A-Za-z_]\w*\b", lines[i - 1]))
    return names


def _declarations(lines, window):
    """0-based indices of the local declarations in the functions around WINDOW."""
    spans = {_function_span(lines, i) for i in window} - {None}
    for start, end in sorted(spans):
        for k in range(start + 1, end):
            if _is_declaration(lines[k]) and lines[k].rstrip().endswith(";"):
                yield k


def swap_declarations(lines, window):
    decls = list(_declarations(lines, window))
    names = _window_names(lines, window)
    for a, b in zip(decls, decls[1:]):
        if b != a + 1 or _indent(lines[a]) != _indent(lines[b]):
            continue
        used = {LOCAL.match(lines[a])[5], LOCAL.match(lines[b])[5]}
        if not used & names:
            continue
        # A declaration whose initializer reads the other one keeps its order.
        if re.search(r"\b" + LOCAL.match(lines[a])[5] + r"\b", lines[b].split("=", 1)[-1]):
            continue
        out = lines.copy()
        out[a], out[b] = out[b], out[a]
        yield f"swap declarations {a + 1}/{b + 1}", out


def flip_sign(lines, window):
    names = _window_names(lines, window)
    seen = set()
    for k in _declarations(lines, window):
        m = LOCAL.match(lines[k])
        if m[3] in SIGN_FLIP and m[5] in names and k not in seen:
            seen.add(k)
            out = lines.copy()
            out[k] = lines[k][:m.start(3)] + SIGN_FLIP[m[3]] + lines[k][m.end(3):]
            yield f"flip sign {m[5]}", out
    spans = {_function_span(lines, i) for i in window} - {None}
    for start, _ in sorted(spans):
        head = start
        while head > 0 and "(" not in lines[head]:
            head -= 1
        for m in re.finditer(r"\b([us](?:8|16|32))(\s+)(\w+)(?=\s*[,)])", lines[head]):
            if m[3] in names:
                out = lines.copy()
                out[head] = lines[head][:m.start(1)] + SIGN_FLIP[m[1]] + lines[head][m.end(1):]
                yield f"flip sign parameter {m[3]}", out


def toggle_cast(lines, window):
    for i in sorted(window):
        line = lines[i - 1] if 0 < i <= len(lines) else ""
        for m in re.finditer(r"\(s32\)\s*", line):
            out = lines.copy()
            out[i - 1] = line[:m.start()] + line[m.end():]
            yield f"drop cast line {i}", out
        m = re.search(r"(?<![\w)\]])(\w+(?:->\w+)+)(?=\s*[-+*/<>=!])", line)
        if m and "(s32)" not in line[max(0, m.start() - 6):m.start()]:
            out = lines.copy()
            out[i - 1] = line[:m.start()] + "(s32)" + line[m.start():]
            yield f"add cast {m[1]}", out


OPERAND = r"[A-Za-z_]\w*(?:(?:->|\.)\w+|\[\w+\])*|\d+"
COMMUTATIVE = re.compile(rf"(?<![\w>.\]])({OPERAND}) ([+*&|^]|==|!=) ({OPERAND})(?![\w(\[]|->|\.)")
RELATION = re.compile(rf"(?<![\w>.\]])({OPERAND}) (<=|>=|<|>) ({OPERAND})(?![\w(\[]|->|\.)")
MIRROR = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}


def _rewrite_each(lines, window, pattern, replace, label):
    for i in sorted(window):
        if not 0 < i <= len(lines):
            continue
        line = lines[i - 1]
        for m in pattern.finditer(line):
            changed = replace(m)
            if changed is None or changed == m[0]:
                continue
            out = lines.copy()
            out[i - 1] = line[:m.start()] + changed + line[m.end():]
            yield f"{label} line {i}: {m[0].strip()}", out


def swap_operands(lines, window):
    return _rewrite_each(lines, window, COMMUTATIVE, lambda m: f"{m[3]} {m[2]} {m[1]}",
                         "swap operands")


def mirror_relation(lines, window):
    return _rewrite_each(lines, window, RELATION, lambda m: f"{m[3]} {MIRROR[m[2]]} {m[1]}",
                         "mirror relation")


def not_zero(lines, window):
    def swap(m):
        return f"{m[1]} == 0" if m[0].startswith("!") else f"!{m[1]}"
    pattern = re.compile(rf"!({OPERAND})(?![\w(\[]|->|\.|\s*=)|\b({OPERAND}) == 0\b")
    for label, out in _rewrite_each(lines, window, pattern,
                                    lambda m: f"{m[1]} == 0" if m[1] else f"!{m[2]}", "not zero"):
        yield label, out


def explicit_zero_test(lines, window):
    pattern = re.compile(rf"\bif \(({OPERAND})\)|\bif \(({OPERAND}) != 0\)")
    return _rewrite_each(lines, window, pattern,
                         lambda m: f"if ({m[1]} != 0)" if m[1] else f"if ({m[2]})",
                         "explicit zero test")


def shift_multiply(lines, window):
    def swap(m):
        if m[2] == "<<":
            n = int(m[3])
            return f"{m[1]} * {1 << n}" if 0 < n < 16 else None
        n = int(m[3])
        return f"{m[1]} << {n.bit_length() - 1}" if n > 1 and n & (n - 1) == 0 else None
    pattern = re.compile(rf"({OPERAND}) (<<|\*) (\d+)\b")
    return _rewrite_each(lines, window, pattern, swap, "shift multiply")


def negative_add(lines, window):
    pattern = re.compile(r"\+ -(\d+)\b|- (\d+)\b")
    return _rewrite_each(lines, window, pattern,
                         lambda m: f"- {m[1]}" if m[1] else f"+ -{m[2]}", "negative add")


def inline_temporary(lines, window):
    """Replace a single-use `T v = expr;` local near the window with `(expr)` at its use."""
    names = _window_names(lines, window)
    for k in _declarations(lines, window):
        m = re.match(r"^\s+(?:const )?\w+\s+\**(\w+) = ([^;]+);\s*$", lines[k])
        if not m or m[1] not in names:
            continue
        span = _function_span(lines, k + 1)
        if span is None:
            continue
        uses = [(j, u) for j in range(k + 1, span[1])
                for u in re.finditer(r"\b" + m[1] + r"\b", lines[j])]
        if len(uses) != 1:
            continue
        j, use = uses[0]
        if re.match(r"\s*(=[^=]|\+\+|--|[-+*/&|^]=)", lines[j][use.end():]):
            continue  # written again, not a pure temporary
        out = lines.copy()
        out[j] = lines[j][:use.start()] + f"({m[2].strip()})" + lines[j][use.end():]
        del out[k]
        yield f"inline temporary {m[1]}", out


def flatten_block(lines, window):
    """Drop the braces of a nested `{ decl; ... }` block around the window, moving its
    declarations to the top of the enclosing block (a shorter or longer local lifetime)."""
    done = set()
    for i in sorted(window):
        k = i - 1
        depth = 0
        while k >= 0:  # the nearest unmatched opening brace above line I
            text = lines[k]
            depth += text.count("}") - text.count("{")
            if depth < 0:
                break
            k -= 1
        if k < 0 or k in done or lines[k].strip() != "{":
            continue
        done.add(k)
        end, depth = k, 0
        for end in range(k, len(lines)):
            depth += lines[end].count("{") - lines[end].count("}")
            if depth == 0:
                break
        if lines[end].strip() != "}":
            continue
        shift = min((_indent(d) for d in lines[k + 1:end] if d.strip()), default=0) - _indent(lines[k])
        inner = [d[shift:] if d[:shift].isspace() else d for d in lines[k + 1:end]]
        decls = [d for d in inner if _is_declaration(d) and d.rstrip().endswith(";")]
        if not decls:
            continue
        # Declarations go to the enclosing block's top, after its own declarations.
        top = k - 1
        while top >= 0 and "{" not in lines[top]:
            top -= 1
        if top < 0:
            continue
        insert = top + 1
        while insert < k and (_is_declaration(lines[insert]) or not lines[insert].strip()):
            insert += 1
        body, hoisted = [], []
        for d in inner:
            if d in decls:
                m = re.match(r"^(\s+)([^=;]+?)\s*=\s*([^;]+);\s*$", d)
                if m:
                    name = re.findall(r"\w+", m[2])[-1]
                    hoisted.append(f"{m[1]}{m[2]};\n")
                    body.append(f"{m[1]}{name} = {m[3]};\n")
                else:
                    hoisted.append(d)
            else:
                body.append(d)
        out = lines[:insert] + hoisted + lines[insert:k] + body + lines[end + 1:]
        yield f"flatten block {k + 1}", out


def split_initializer(lines, window):
    """`T v = e;` as the last declaration of a block becomes `T v;` then `v = e;`."""
    names = _window_names(lines, window)
    for k in _declarations(lines, window):
        m = re.match(r"^(\s+)([^=;(]+?)\s*=\s*([^;]+);\s*$", lines[k])
        if not m or k + 1 >= len(lines) or _is_declaration(lines[k + 1]):
            continue
        name = re.findall(r"\w+", m[2])[-1]
        if name not in names:
            continue
        out = lines.copy()
        out[k:k + 1] = [f"{m[1]}{m[2]};\n", f"{m[1]}{name} = {m[3]};\n"]
        yield f"split initializer {name}", out


def _indent(line):
    return len(line) - len(line.lstrip())


RULES = {
    "swap statements": swap_statements,
    "move statement": move_statement,
    "swap declarations": swap_declarations,
    "swap operands": swap_operands,
    "mirror relation": mirror_relation,
    "inline temporary": inline_temporary,
    "flip sign": flip_sign,
    "toggle cast": toggle_cast,
    "not zero": not_zero,
    "explicit zero test": explicit_zero_test,
    "shift multiply": shift_multiply,
    "negative add": negative_add,
    "flatten block": flatten_block,
    "split initializer": split_initializer,
}


def candidates(text: str, diag: Diagnosis, rule_cap: int = RULE_CAP, step_cap: int = STEP_CAP):
    """Yield (mismatch class, rule, label, text) rewrites for DIAG's classes and lines."""
    if not diag.lines:
        return
    lines = text.splitlines(keepends=True)
    seen = {text}
    emitted = 0
    for klass in diag.classes:
        for rule in RULES_BY_CLASS.get(klass, ()):
            count = 0
            for label, out in RULES[rule](lines, diag.lines):
                changed = _join(out)
                if changed in seen:
                    continue
                seen.add(changed)
                yield klass, rule, label, changed
                count += 1
                emitted += 1
                if emitted >= step_cap:
                    return
                if count >= rule_cap:
                    break


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("name")
    parser.add_argument("unit", help="unit path relative to src, without .c")
    parser.add_argument("--seed", type=Path, help="full-unit candidate (default: the unit)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    unit = ROOT / "src" / (args.unit + ".c")
    text = (args.seed or unit).read_text()
    try:
        find_function(text, args.name)
    except VariantError as error:
        parser.error(str(error))
    diag = diagnose(text, args.name, unit)
    rewrites = [dict(mismatch_class=k, rule=r, label=l) for k, r, l, _ in candidates(text, diag)]
    if args.json:
        print(json.dumps(dict(diagnosis=diag.as_dict(), rewrites=rewrites), indent=2))
    else:
        print(f"{args.name}: exact {diag.exact}, classes {', '.join(diag.classes) or 'none'}, "
              f"lines {sorted(diag.lines)}{' (abstain)' if diag.abstain else ''}")
        for row in rewrites:
            print(f"  [{row['mismatch_class']}] {row['label']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
