#!/usr/bin/env python3
"""Compile one function of a ProDG unit without its neighbours' bodies.

GCC 2.95 at -O2 compiles a unit function by function, so while a search edits one
definition, almost all of cc1's time goes to neighbours whose code never changes.
`reduce_unit` drops those bodies from preprocessed text and keeps each one that can reach
outside itself:

- `inline` functions, whose body becomes part of a caller;
- bodies with `static`, `extern` or `typedef`, which place data or leave
  file-scope declarations behind.

A body calling a function nothing has declared yet declares it for the rest of the file, so
it is reduced to those calls instead. An emptied non-static definition becomes a prototype,
which costs cc1 less than an empty function and gives callers the same reference.

A reduced compile is a filter, never a verdict. score_fn.py compiles the first candidate of
each distinct surrounding text both ways and uses the reduced form only when the two reports
agree. order_search.py, variant_search.py and sweep.py then take plain mismatches from it. A
MATCH is always scored on the full unit, and so is the best variant of a search or sweep.
A syntax error's text is reused only after the first one read the same as the full unit's.
`LSW1_FULL_UNIT=1` turns all of this off.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prodg_cc  # noqa: E402

# Literals, comments and directives, blanked before looking for braces.
_OPAQUE = re.compile(r"""^[ \t]*\#(?:[^\n\\]|\\\n|\\[^\n])*|/\*.*?\*/|//[^\n]*"""
                     r"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.M | re.S)
_BRACE = re.compile(r"[{}]")
_HEAD_NAME = re.compile(r"\b(?!__attribute__\b)([A-Za-z_]\w*)\s*\(")
_KEEP_HEAD = re.compile(r"\b(?:inline|__inline|__inline__)\b")
_KEEP_BODY = re.compile(r"\b(?:static|extern|typedef)\b|^[ \t]*#", re.M)
_STATIC = re.compile(r"\bstatic\b")
_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_IDENT = re.compile(r"[A-Za-z_]\w*")
_NOT_CALLS = frozenset("auto break case char const continue default do double else enum float for goto "
                       "if int long register return short signed sizeof struct switch union unsigned "
                       "void volatile while asm __asm__ typeof __typeof__ __alignof__ __attribute__ "
                       # cc1 knows these undeclared; calling one adds no declaration
                       "abs labs fabs fabsf fabsl sqrt sqrtf sin sinf cos cosf ffs alloca memcpy memcmp "
                       "memset strcpy strcmp strlen exit _exit abort".split())


class Definition(NamedTuple):
    name: str
    start: int   # just after the previous top-level declaration
    open: int    # its `{`
    end: int     # just past its `}`


def mask(text: str) -> str:
    """TEXT with literals, comments and directives blanked; offsets are unchanged."""
    return _OPAQUE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def definitions(masked: str) -> list[Definition] | None:
    """Top-level function definitions of MASKED text, or None when its braces do not balance."""
    found, depth, start, open_at = [], 0, 0, 0
    for m in _BRACE.finditer(masked):
        if m[0] == "{":
            if depth == 0:
                open_at = m.start()
            depth += 1
            continue
        depth -= 1
        if depth < 0:
            return None
        if depth:
            continue
        semi = masked.rfind(";", start, open_at) + 1
        head = masked[max(start, semi):open_at]
        # `name(params) {` is a body. An initializer has `=`; a K&R parameter list ends in `;`
        # and is left alone, as is anything else this does not recognize.
        if head.rstrip().endswith(")") and "=" not in head:
            name = _HEAD_NAME.search(head)
            if name:
                found.append(Definition(name[1], max(start, semi), open_at, m.end()))
        start = m.end()
    return found if depth == 0 else None


def reduce_unit(text: str, name: str) -> tuple[str, set[str], bool] | None:
    """(TEXT with unrelated bodies removed, names of the reduced functions, whether one followed NAME),
    or None when TEXT cannot be split or defines NAME other than once. TEXT must already be
    preprocessed."""
    masked = mask(text)
    defs = definitions(masked)
    if defs is None or sum(d.name == name for d in defs) != 1:
        return None
    seen: set[str] = set()   # identifiers in the text kept so far
    parts: list[str] = []
    bodies: set[str] = set()
    pos = 0
    passed = after = False
    for d in defs:
        passed |= d.name == name
        seen.update(_IDENT.findall(masked, pos, d.open))
        body = masked[d.open:d.end]
        keep = (d.name == name or d.name in bodies or _KEEP_HEAD.search(masked, d.start, d.open)
                or _KEEP_BODY.search(body))
        parts.append(text[pos:d.open])
        if keep:
            seen.update(_IDENT.findall(body))
            parts.append(text[d.open:d.end])
        else:
            after |= passed
            bodies.add(d.name)
            # After NAME such a declaration cannot reach it, and may only restate NAME's region.
            implicit = [] if passed else [
                c for c in dict.fromkeys(_CALL.findall(body))
                if c not in seen and c not in _NOT_CALLS and not c.startswith("__builtin_")
                and not re.search(rf"\*\s*{c}\b", body)]  # a local function pointer
            seen.update(implicit)
            stub = " ".join(f"{c}();" for c in implicit)
            parts.append((f"{{ {stub} }}" if stub
                          or _STATIC.search(masked, d.start, d.open) else ";")
                         + "\n" * body.count("\n"))  # diagnostics keep their line numbers
        pos = d.end
    parts.append(text[pos:])
    return "".join(parts), bodies, after


_SLOT = "int lsw1_reducer_slot;"
_DEFINE = re.compile(r"^[ \t]*#[ \t]*(?:define|undef)\b(?:[^\n\\]|\\\n|\\[^\n])*\n?", re.M)
_DIRECTIVE = re.compile(r"^[ \t]*#", re.M)


class Unit(NamedTuple):
    """One unit's text around the edited region, preprocessed and reduced once."""
    before: str
    after: str
    head: str                # reduced preprocessed text before the region
    tail: str                # and after it
    macros: str              # `#define` lines in force at the region
    removed: frozenset[str]  # functions whose bodies were removed
    removed_after: bool      # some of them follow the region
    file: str                # source name the diagnostics use
    positional: frozenset[str]  # `__LINE__` and the like, and the macros using them


class Reducer:
    """Reduced compiles of ProDG candidates, one instance per process.

    The region is the candidate's definition plus the declarations directly above it; the
    rest of the unit is preprocessed and reduced once and reused while its text is the same.
    STATE is an optional directory where the workers of one search share comparisons."""

    def __init__(self, state: Path | None = None):
        self.state = state
        self.units: dict[tuple, Unit | None] = {}
        self.recent: dict[tuple, Unit] = {}
        self.trust: dict[str, bool] = {}
        self.error: str | None = None   # the last candidate's diagnostics, worded as the full unit's
        self.error_key = ""
        self.errors: dict[str, bool] = {}  # whether that text equalled the full unit's so far
        self.targets: dict[str, Path] = {}  # retail object found for each function
        self.full: dict[tuple[str, bytes], tuple] = {}  # unverified matches of identical objects

    def compile(self, text: str, symbol: str, flags: list[str], source: Path, out: Path,
                tools: prodg_cc.Toolchain) -> str | None:
        """Compile TEXT's SYMBOL to OUT; the key `agrees` and `record` take, or None when only
        the full unit will do (unsupported text, a compile error, a failed comparison)."""
        self.error = None
        cpp_flags, cc1_flags, _source, _out = prodg_cc.split_flags(flags)
        found = self._unit(text, symbol, cpp_flags, source, out.parent, tools)
        if not found:
            return None
        unit, region = found
        defined = definitions(mask(region))
        # A directive in the region could reach the text after it.
        if defined is None or unit.after and _DIRECTIVE.search(region) \
                or not unit.positional.isdisjoint(_IDENT.findall(region)):
            return None
        if any(d.name in unit.removed for d in defined):
            return None  # the full unit reports a redefinition
        # A removed body after the region compiles against the region's declarations and the
        # candidate's signature, so there the comparison holds only for that exact text.
        target = next((d for d in defined if d.name == symbol), None)
        if target is None:
            return None
        context = region[:target.open] + region[target.end:] if unit.removed_after else ""
        digest = hashlib.sha256()
        for part in (symbol, *flags, unit.before, unit.after, context):
            digest.update(part.encode() + b"\0")
        key = digest.hexdigest()
        if self.agrees(key) is False:
            return None
        try:
            line = f'#line {unit.before.count(chr(10)) + 1} "{unit.file}"\n'
            body = self._cpp(unit.macros + line + region + "\n", cpp_flags, out.parent / "region_only.c", tools)
            pre = out.with_suffix(".i")
            pre.write_text(unit.head + body + unit.tail)
            prodg_cc.compile_preprocessed(pre, out.with_suffix(".prodg.s"), out, tools.cc1, tools.as_bin,
                                          tools.dtk, cc1_flags, ["-mgekko"], base_dir=tools.root)
        except prodg_cc.CompileError as e:
            # Nothing follows the region, so its diagnostics are the full unit's: the caller
            # checks that on the function's first error and then relies on it.
            if not unit.after and str(e).startswith("prodg_cc: compile (cc1) failed"):
                self.error = str(e).replace(str(out.with_suffix("")), str(out.with_name("candidate")))
                self.error_key = key
            return None
        return key

    def agrees(self, key: str) -> bool | None:
        """Whether KEY's reduced and full reports agreed, or None before the first comparison."""
        if key not in self.trust and self.state:
            try:
                self.trust[key] = (self.state / f"{key}.trust").read_text() == "1"
            except OSError:
                pass
        return self.trust.get(key)

    def record(self, key: str, agreed: bool) -> None:
        self.trust[key] = agreed
        if self.state:
            tmp = self.state / f"{key}.{os.getpid()}"
            tmp.write_text("1" if agreed else "0")
            tmp.replace(self.state / f"{key}.trust")

    def _cpp(self, text: str, flags: list[str], path: Path, tools: prodg_cc.Toolchain) -> str:
        path.write_text(text)
        out = path.with_suffix(".i")
        prodg_cc.run([*tools.cpp, *flags, str(path), str(out)], "preprocess (CPP)", None, tools.root)
        return out.read_text()

    def _unit(self, text, symbol, cpp_flags, source, tmp, tools) -> tuple[Unit, str] | None:
        slot = (symbol, *cpp_flags)
        for unit in (self.recent.get(slot), self.recent.get(tuple(cpp_flags))):
            if unit and len(text) >= len(unit.before) + len(unit.after) and text.startswith(unit.before) \
                    and text.endswith(unit.after):
                return unit, text[len(unit.before):len(text) - len(unit.after)]
        from variant_search import VariantError, find_function
        try:
            fn = find_function(text, symbol)
        except VariantError:
            return None
        cut = max((d.end for d in definitions(mask(fn.before)) or []), default=0)
        for m in _DIRECTIVE.finditer(fn.before, cut):  # directives stay outside the region
            end = fn.before.find("\n", m.start())
            while end > 0 and fn.before[end - 1] == "\\":
                end = fn.before.find("\n", end + 1)
            cut = max(cut, end + 1 if end >= 0 else len(fn.before))
        before, after = text[:cut], fn.tail[1:]
        if not after.strip():
            region, after = text[cut:], ""
        else:
            region = text[cut:len(text) - len(after)]
        key = (before, after, *cpp_flags)
        if key not in self.units:
            self.units.clear()  # one unit at a time: sweeps move on, searches stay
            self.units[key] = self._reduce(before, after, cpp_flags, source, tmp, tools)
        unit = self.units[key]
        if unit is None:
            return None
        self.recent = {slot: unit} | ({} if after else {tuple(cpp_flags): unit})
        return unit, region

    def _reduce(self, before, after, cpp_flags, source, tmp, tools) -> Unit | None:
        name, file = "lsw1_reducer_slot", tmp / f"unit_{source.name}"  # SOURCE itself may be in TMP
        try:
            pre = self._cpp(f"{before}\n{_SLOT}\n{after}", ["-dD", *cpp_flags], file, tools)
            pre = pre.replace(f"/{file.name}\"", f"/{source.name}\"")
            # -dD does not report `#undef`; -dM lists the macros left at the region.
            macros = self._cpp(f"{before}\n", ["-dM", *cpp_flags], file, tools)
        except prodg_cc.CompileError:
            return None
        if pre.count(_SLOT) != 1:  # the region is inside a disabled branch, or repeated
            return None
        positional = set("__LINE__ __FILE__ __BASE_FILE__ __INCLUDE_LEVEL__".split())
        uses = [(names[1], set(names[2:])) for names in map(_IDENT.findall, macros.splitlines()) if len(names) > 1]
        while found := {name for name, used in uses if name not in positional and used & positional}:
            positional |= found
        plain = _DEFINE.sub(lambda m: "\n" * m[0].count("\n"), pre)
        reduced = reduce_unit(plain.replace(_SLOT, f"void {name}(void) {{}}"), name)
        if reduced is None:
            return None
        text, bodies, removed_after = reduced
        head, marker, tail = text.partition(f"void {name}(void) {{}}")
        if not marker:
            return None
        return Unit(before, after, head, tail, macros, frozenset(bodies), removed_after, str(tmp / source.name),
                    frozenset(positional))
