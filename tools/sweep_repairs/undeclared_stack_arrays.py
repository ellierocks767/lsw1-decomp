"""Stack arrays m2c indexes but never declares."""

from __future__ import annotations

import re

from . import repair
from ._common import SIZES
from .frames import FRAME, SAVED

SLOT = re.compile(r"&\s*(sp[0-9A-F]+)\b|\b(sp[0-9A-F]+)\[")
HEAD = re.compile(r"^(?=\S)[^\n;]*\)\s*\{\n", re.M)
SCALAR = "|".join(SIZES)
BUFFER = re.compile(r"^[ \t]+char sp(?P<off>[0-9A-F]+)\[(?P<n>\w+)\];", re.M)
LOADS = {"lbz": "u8", "lha": "s16", "lhz": "u16", "lwz": "s32", "lfs": "f32", "lfd": "f64"}


def _declared(body: str) -> set[str]:
    return set(re.findall(r"^[ \t]+[\w ]+?[ *]+(sp[0-9A-F]+)(?:\[[^\]]*\])*;", body, re.M))


def _instructions(asm: str) -> str:
    return "\n".join(m.group(1) for m in re.finditer(r"\*/\s*(.+)$", asm, re.M)) or asm


def _element(body: str, v: str) -> str:
    """The element type the draft uses for slot V: an array cast, then a pointer local that
    takes its address, then a direct dereference; `s32` when it shows none."""
    cast = re.search(rf"\(({SCALAR}) \(\*\)\[\w*\]\)\s*&{v}\b", body)
    if cast:
        return cast[1]
    for pointer in re.findall(rf"\b(\w+) = &{v};", body):
        decl = re.search(rf"^[ \t]+({SCALAR}) \*{pointer};", body, re.M)
        if decl:
            return decl[1]
    deref = re.search(rf"\*\(({SCALAR}) \*\)\((?:&{v} \+|[\w ]+ \+ &{v}\))", body)
    return deref[1] if deref else "s32"


def _frame_offsets(body: str, size: int) -> str:
    """BODY with m2c's `(sp - SIZE) + K`, the raw stack pointer plus a slot offset, as `&spK`,
    also through a local that holds `sp - SIZE`."""
    base = rf"sp - (?:0x{size:X}|{size})\b"
    holders = re.findall(rf"^[ \t]+(\w+) = {base};", body, re.M)
    for expr in [rf"\({base}\)", *(rf"\b{h}\b" for h in holders)]:
        body = re.sub(rf"{expr} \+ (0x[0-9A-F]+|\d+)\b",
                      lambda m: f"(s8 *) &sp{int(m.group(1), 0):X}", body)
    for h in holders:
        if len(re.findall(rf"\b{h}\b", body)) == 2:  # its declaration and this assignment
            body = re.sub(rf"^[ \t]+{h} = {base};\n", "", body, flags=re.M)
    return body


@repair("frame", 5)
def undeclared_stack_arrays(body: str, asm: str) -> str:
    """BODY with a declaration for each `spXX` slot it indexes or takes the address of without
    declaring. m2c resolves such a slot as an array and prints no local for it, and
    `stack_arrays` can only fold it into a declared lower slot. The array reaches the next slot
    the draft names, or the first callee-saved slot (else the frame top) of the target.
    Unchanged when the target opens no frame or a slot is used as a struct."""
    insns = _instructions(asm)
    frame, head = FRAME.search(insns), HEAD.search(body)
    if not frame or not head:
        return body
    size = int(frame.group(1), 16)
    body = _frame_offsets(body, size)
    saved = [int(m.group(1), 16) for m in SAVED.finditer(insns)]
    top = min(saved) if saved else size
    named = sorted({int(x, 16) for x in re.findall(r"\b(?:unk)?sp([0-9A-F]+)\b", body)} | {top})
    slots = sorted({a or b for a, b in SLOT.findall(body)} - _declared(body), key=lambda s: int(s[2:], 16))
    decls = []
    for v in slots:
        off = int(v[2:], 16)
        if off >= top or re.search(rf"\b{v}(?:\.|->)", body):
            continue
        kind = _element(body, v)
        count = (min(n for n in named if n > off) - off) // SIZES[kind]
        if not count:
            continue
        decls.append(f"    {kind} {v}[{count}];\n")
        body = re.sub(rf"\((?:[^()]|\([^()]*\))*\(\*\)\[\w*\]\)\s*&{v}\b", v, body)
        body = body.replace(f"(&{v})[", f"{v}[")
        # m2c's `x + &sp8` counts bytes, whatever the element type.
        body = re.sub(rf"&{v}(?= \+)|(?<=\+ )&{v}\b", f"(s8 *) {v}", body)
        body = re.sub(rf"&{v}\b(?!\[)", v, body)
    if not decls:
        return body
    head = HEAD.search(body)
    return body[:head.end()] + "".join(decls) + body[head.end():]


@repair("frame", 40)
def buffer_reads(body: str, asm: str) -> str:
    """BODY with each undeclared bare `spXX` value that lies inside a declared `char` buffer as a
    typed read of that buffer; the type is the one opcode the target loads the slot with.
    Runs after the frame repairs that add those buffers."""
    insns = _instructions(asm)
    for v in sorted(set(re.findall(r"(?<!&)\b(sp[0-9A-F]+)\b(?!\[|\.|->)", body)) - _declared(body)):
        off = int(v[2:], 16)
        ops = set(re.findall(rf"^(\w+) [rf]\d+, 0x{off:x}\(r1\)", insns, re.M))
        kind = LOADS.get(ops.pop()) if len(ops) == 1 else None
        if not kind or re.search(rf"&\s*{v}\b|\b{v}(?:\[|\.|->)", body):
            continue
        for m in BUFFER.finditer(body):
            base = int(m["off"], 16)
            if base < off < base + int(m["n"], 0):
                body = re.sub(rf"\b{v}\b", f"(*({kind} *) (sp{m['off']} + 0x{off - base:X}))", body)
                break
    return body
