#!/usr/bin/env python3
"""Facts about retail addresses, each with its status and evidence.

`config/GL5E4F/facts.jsonl` holds one JSON record per line. A fact is a claim
about the function or data object at one retail address:

    {"id": "3f2a9c01d4", "addr": "0x800035F0", "kind": "note",
     "value": "retries the size seek until it succeeds", "status": "proven",
     "evidence": "loop at 0x80003864 branches back after NuFileSeek < 0",
     "by": "claude", "date": "2026-12-08"}

`status` says how much the claim is worth:

  proven    target assembly, relocations or runtime evidence show it; `evidence`
            names the instructions, relocation or capture
  likely    a heuristic or donor lead points at it (OpenSaga, the JP PC pair, a
            call-graph match); `evidence` names the lead
  asserted  someone stated it (Ellie's gameplay answer, a reviewer); `evidence`
            names who and when

Kinds: `name` (a proposed symbol name), `type` (a C type of the object), `sig`
(a function prototype), `field` (`value` is `OFFSET NAME TYPE` of a structure the
object points at) and `note` (anything else worth keeping beside the address).

Facts never override the project's own records. `config/GL5E4F/symbols.txt`,
the headers and the target assembly decide; a `name` fact that differs from
symbols.txt is a pending rename for `tools/ls1_rename.py`, and a name listed in
`docs/symbol_donors/rejected_renames.tsv` for that address is refused. Facts are
not matching progress.

A retraction is a record `{"retract": ID, "reason": ..., "by": ..., "date": ...}`;
the file is append-only, so `git blame` keeps who said what.

    python3 tools/lsw1_facts.py add 0x800035F0 note "..." --status proven --evidence "..."
    python3 tools/lsw1_facts.py list [ADDR]
    python3 tools/lsw1_facts.py retract ID --reason "..."
    python3 tools/lsw1_facts.py check            # validate every record (CI-safe)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FACTS = ROOT / "config/GL5E4F/facts.jsonl"
STATUSES = ("proven", "likely", "asserted")
KINDS = ("name", "type", "sig", "field", "note")
_NAME_RE = re.compile(r"^[A-Za-z_]\w*$")
_ADDR_RE = re.compile(r"^0x[0-9A-Fa-f]{8}$")


class FactError(ValueError):
    """A record that must not be written."""


@dataclass
class Fact:
    id: str
    addr: int
    kind: str
    value: str
    status: str
    evidence: str
    by: str
    date: str
    line: int = 0
    retracted: dict | None = field(default=None)

    def to_json(self) -> dict:
        out = {"id": self.id, "addr": f"0x{self.addr:08X}", "kind": self.kind, "value": self.value,
               "status": self.status, "evidence": self.evidence, "by": self.by, "date": self.date}
        if self.retracted is not None:
            out["retracted"] = self.retracted
        return out


def fact_id(addr: int, kind: str, value: str, status: str, evidence: str) -> str:
    blob = json.dumps([f"0x{addr:08X}", kind, value, status, evidence], separators=(",", ":"))
    return hashlib.sha1(blob.encode()).hexdigest()[:10]


def today() -> str:
    return _dt.date.today().isoformat()


def default_author() -> str:
    return os.environ.get("LSW1_AGENT") or os.environ.get("USER") or "agent"


def parse_addr(text: str | int) -> int:
    if isinstance(text, int):
        return text
    text = text.strip()
    m = re.fullmatch(r"(?:fn_|lbl_)?(?:0x)?([0-9A-Fa-f]{8})", text)
    if not m:
        raise FactError(f"address must be 0x followed by 8 hex digits, got {text!r}")
    return int(m.group(1), 16)


def validate(addr: int, kind: str, value: str, status: str, evidence: str,
             rejected: dict[int, set[str]] | None = None) -> None:
    if kind not in KINDS:
        raise FactError(f"kind must be one of {', '.join(KINDS)}")
    if status not in STATUSES:
        raise FactError(f"status must be one of {', '.join(STATUSES)}")
    if not value.strip():
        raise FactError("value is empty")
    if "\n" in value:
        raise FactError("value must be one line")
    if not evidence.strip():
        raise FactError(f"a {status} fact needs evidence: name the instructions, lead or person behind it")
    if kind == "name":
        if not _NAME_RE.match(value):
            raise FactError(f"{value!r} is not a C identifier")
        if rejected and value in rejected.get(addr, set()):
            raise FactError(f"{value} was rejected for 0x{addr:08X} (docs/symbol_donors/rejected_renames.tsv)")
    if kind == "field" and len(value.split(None, 2)) < 3:
        raise FactError("a field fact is `OFFSET NAME TYPE`, e.g. `0x1C timer f32`")


class FactStore:
    """Reads the append-only file; writes only by appending a validated line."""

    def __init__(self, path: Path = FACTS):
        self.path = path
        self.facts: dict[str, Fact] = {}
        self.errors: list[str] = []
        self.load()

    def load(self) -> None:
        self.facts.clear()
        self.errors.clear()
        if not self.path.is_file():
            return
        for n, raw in enumerate(self.path.read_text().splitlines(), 1):
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError as exc:
                self.errors.append(f"line {n}: not JSON ({exc})")
                continue
            if "retract" in rec:
                target = self.facts.get(str(rec["retract"]))
                if target is None:
                    self.errors.append(f"line {n}: retracts unknown id {rec['retract']}")
                else:
                    target.retracted = {k: rec.get(k, "") for k in ("reason", "by", "date")}
                continue
            try:
                addr = parse_addr(rec["addr"])
                fact = Fact(id=str(rec["id"]), addr=addr, kind=rec["kind"], value=rec["value"],
                            status=rec["status"], evidence=rec.get("evidence", ""),
                            by=rec.get("by", ""), date=rec.get("date", ""), line=n)
                validate(addr, fact.kind, fact.value, fact.status, fact.evidence)
            except (KeyError, FactError) as exc:
                self.errors.append(f"line {n}: {exc}")
                continue
            if fact.id != fact_id(addr, fact.kind, fact.value, fact.status, fact.evidence):
                self.errors.append(f"line {n}: id {fact.id} does not match the record")
            if fact.id in self.facts:
                self.errors.append(f"line {n}: duplicate id {fact.id}")
            self.facts[fact.id] = fact

    def at(self, addr: int, include_retracted: bool = False) -> list[Fact]:
        return [f for f in self.facts.values()
                if f.addr == addr and (include_retracted or f.retracted is None)]

    def addresses(self) -> set[int]:
        return {f.addr for f in self.facts.values()}

    def _append(self, rec: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as handle:
            handle.write(json.dumps(rec, separators=(", ", ": ")) + "\n")

    def add(self, addr: int, kind: str, value: str, status: str, evidence: str, by: str = "",
            rejected: dict[int, set[str]] | None = None) -> Fact:
        value, evidence = value.strip(), evidence.strip()
        validate(addr, kind, value, status, evidence, rejected)
        fid = fact_id(addr, kind, value, status, evidence)
        if fid in self.facts and self.facts[fid].retracted is None:
            return self.facts[fid]
        if fid in self.facts:
            raise FactError(f"the same fact {fid} was retracted; record a new reason or evidence instead")
        fact = Fact(fid, addr, kind, value, status, evidence, by or default_author(), today())
        rec = fact.to_json()
        self._append(rec)
        self.load()
        return self.facts[fid]

    def retract(self, fid: str, reason: str, by: str = "") -> Fact:
        fact = self.facts.get(fid)
        if fact is None:
            raise FactError(f"no fact {fid}")
        if fact.retracted is not None:
            raise FactError(f"fact {fid} is already retracted")
        if not reason.strip():
            raise FactError("a retraction needs a reason")
        self._append({"retract": fid, "reason": reason.strip(), "by": by or default_author(), "date": today()})
        self.load()
        return self.facts[fid]


def _rejected() -> dict[int, set[str]]:
    sys.path.insert(0, str(ROOT / "tools"))
    import rejected_renames
    return rejected_renames.load_rejected()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", type=Path, default=FACTS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("addr")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("value")
    p.add_argument("--status", required=True, choices=STATUSES)
    p.add_argument("--evidence", required=True)
    p.add_argument("--by", default="")
    p = sub.add_parser("list")
    p.add_argument("addr", nargs="?")
    p.add_argument("--all", action="store_true", help="include retracted facts")
    p = sub.add_parser("retract")
    p.add_argument("id")
    p.add_argument("--reason", required=True)
    p.add_argument("--by", default="")
    sub.add_parser("check")
    args = ap.parse_args(argv)
    store = FactStore(args.file)
    try:
        if args.cmd == "add":
            fact = store.add(parse_addr(args.addr), args.kind, args.value, args.status, args.evidence,
                             args.by, _rejected())
            print(json.dumps(fact.to_json()))
        elif args.cmd == "list":
            facts = store.at(parse_addr(args.addr), args.all) if args.addr else [
                f for f in store.facts.values() if args.all or f.retracted is None]
            for fact in facts:
                print(json.dumps(fact.to_json()))
        elif args.cmd == "retract":
            print(json.dumps(store.retract(args.id, args.reason, args.by).to_json()))
        elif args.cmd == "check":
            for err in store.errors:
                print(f"{args.file}: {err}", file=sys.stderr)
            print(f"{len(store.facts)} facts, {len(store.errors)} errors")
            return 1 if store.errors else 0
    except FactError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
