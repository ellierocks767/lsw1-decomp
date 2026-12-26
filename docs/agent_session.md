# Agent session

`tools/lsw1_session.py` is one front door to what the checkout already knows about a
retail function: its unit, target assembly, callers and callees, data references, objdiff
percent, C definition, JP PC pair, hillclimb attempts, park reason, facts and local
artifacts. It loads the build once (about 4 s, or 0.5 s when nothing
changed since the last run) and answers each question in about 4 ms.
It wraps the existing tools and does not replace them. `score` runs `score_fn.py`,
`verify` runs `verify_fn.py --strict-symbols`, and `decompile` reads or makes
`work/NAME/` artifacts.

The design borrows from two other decomp toolkits (see
[tooling survey](tooling_survey.md#agent-front-door-review-2026-12-08)). From zkit it takes
one query layer shared by the CLI and MCP, refreshing on every request, exact-shape twins,
and a table saying what each answer does and does not say. From fast-decomp it takes a
resident session, change tokens and a generated brief. From Kintoun it takes the one-call
function brief, which here is `lookup`.

## Running it

```sh
python3 tools/lsw1_session.py info                        # one-shot: the same code path as the session
python3 tools/lsw1_session.py lookup NuFileOpen
python3 tools/lsw1_session.py asm 0x800035F4 max_lines=40 # any address inside a function
python3 tools/lsw1_session.py callers NuFileSeek depth=2
python3 tools/lsw1_session.py twins NuFileOpen near=true
python3 tools/lsw1_session.py help                        # every op, its parameters, says / does not say
python3 tools/lsw1_session.py brief                       # agent guide with examples from this build
python3 tools/lsw1_session.py serve                       # JSON lines on stdin/stdout
python3 tools/lsw1_session.py mcp                         # Model Context Protocol over stdio
```

One-shot commands print the result, with `asm` and `decompile` text first. Add `--json`
for raw JSON. `key=value` sets parameters; a bare first argument fills the op's main
parameter.

### JSON lines

Send one object per line, with `op` plus the op's parameters. `id` is echoed back.

```jsonl
{"id":1,"op":"lookup","function":"NuFileOpen"}
{"id":1,"ok":true,"token":0,"result":{"name":"NuFileOpen","address":"0x800035F0",...}}
{"id":2,"op":"lookup","function":"NuFileOpn"}
{"id":2,"ok":false,"token":0,"error":{"code":"not-found","message":"...","candidates":["NuFileOpen"]}}
```

Error codes are `not-found` (with candidates), `bad-request`, `unknown-op`, `no-asm`,
`no-artifact`, `invalid-fact`, `timeout`, `bad-json` and `internal`. The session stays up
after an error.

### MCP

`mcp` speaks newline-delimited JSON-RPC 2.0 on stdio with the standard library only. It
supports `initialize`, `ping`, `tools/list` and `tools/call`. Read-only ops carry
`readOnlyHint: true`; `score`, `verify`, `annotate` and `retract` do not. Opt in per
session, the same way as the [REA server](research.md#ghidra-and-rea):

```sh
claude --mcp-config tools/lsw1.mcp.json
```

The server is off by default. Its 16 tool descriptions cost context in every turn, and the
one-shot CLI gives the same answers.

## Freshness and `changes_since`

Every request first checks the modification time and size of each input: `symbols.txt`,
`splits.txt`, `report.json`, `facts.jsonl`, `plan.toml`, the `.s` files under
`build/GL5E4F/asm`, the C under `src/`, the PC anchors (the primary checkout's when a
worktree has none), the hillclimb ledger directory and `rejected_renames.tsv`. The check takes about 4 ms. When an input changed, the session
reloads it. It then hashes every function's answer (name, size, unit, calls, references,
objdiff percent, C definition, PC pair, ledger, park, facts and instruction words) and
gives each function whose hash moved the next token.

Every answer carries the current `token`. `changes_since token=N` lists the functions
whose answer changed after N, and which inputs changed. After a rebuild, a rename or a new
C definition, re-read those functions and nothing else. A one-shot run always starts at
token 0, so tokens are only meaningful within one `serve` or `mcp` process.

`info` reports `report_older_than_src`. If it is true, run `tools/build-quiet`: the session
reads the build and does not rebuild it.

## Facts

`config/GL5E4F/facts.jsonl` is an append-only record of claims about retail addresses.
Write facts with `annotate` or `tools/lsw1_facts.py add`; read them in `lookup` and
`facts`. Each fact carries a status:

| Status | Use when | `evidence` names |
|---|---|---|
| `proven` | target assembly, relocations or a runtime capture show it | the instructions, relocation or capture |
| `likely` | a heuristic or donor lead points at it (OpenSaga, the JP PC pair, a call-graph match) | the lead |
| `asserted` | someone stated it, such as Ellie's gameplay answer or a reviewer | who and when |

The kinds are `name`, `type`, `sig`, `field` (`OFFSET NAME TYPE`) and `note`. A record
without evidence is refused. So is a `name` that is not a C identifier or that
`rejected_renames.tsv` lists for that address. A fact is not progress, and it never
overrides `symbols.txt`, the headers or target assembly. A `name` fact that differs from
`symbols.txt` is shown as a pending rename for `tools/ls1_rename.py`. A retraction is a new
record with a reason, so `git blame` keeps the history. `tools/lsw1_facts.py check`
validates the file and its ids.

## What each answer says

| Op | Says | Does not say |
|---|---|---|
| `info` | which inputs were read, their age, counts, token | that the build matches your sources |
| `functions` | symbols filtered by name, unit, status and size, with objdiff percent | strict verification or promotion |
| `lookup` | unit, direct callers and callees, data the code addresses, data tables pointing at it, objdiff percent, defining C file, JP PC pair and audit, hillclimb attempts, park, facts, local artifacts | indirect callers, strict verification, or that a `likely` fact or a PC pair is right |
| `asm` | retail instructions with resolved relocations | anything about your compiled object |
| `callers` / `callees` | direct `bl` and `@ha`/`@l` references, to a depth | calls through computed pointers |
| `xrefs` | functions addressing a data symbol through `@ha`/`@l`/`@sda21` | accesses through a base register after the first load |
| `twins` | retail functions with the same instruction shape, or ranked near shapes | that a twin's C compiles to this function |
| `decompile` | Ghidra (GC), the JP PC body (supported pairs only) or an m2c draft | matching source |
| `score` | whether the compiled function equals retail, and the first difference | acceptance |
| `verify` | VERIFIED or the first strict difference on the current build | PROMOTED |
| `facts` | recorded claims with status, evidence, author and date | that a claim is right |
| `changes_since` | functions whose answer changed after a token | changes before the process started |

An objdiff percentage of 100 is not VERIFIED, and VERIFIED is not PROMOTED
([invariants](../AGENTS.md#invariants)).

## Twins

`twins` reduces each function of 12 or more instructions to its shape: the mnemonic plus
operand kinds, from `pattern_library.shape`. Register numbers, offsets, constants and
targets are dropped. Functions with identical shapes form a family. Without a function,
`twins` lists families that mix matched (objdiff 100 with a C definition) and unmatched
functions. With `near=true`, it ranks matched functions by the Jaccard overlap of their
4-instruction shape windows.

Measured on `74ff9ce4` (4,315 functions, 528 unmatched, 720,108 B):

- 122 exact-shape families of two or more functions. 118 are fully matched, one is mixed
  (`fn_8011AC30`, 104 B, shaped like `fn_8011AC98`) and three are fully unmatched
  (2,232 B).
- Near twins at a score of 0.5 or more: 4 unmatched functions (2,236 B), led by
  `Move_DROIDEKA` (528 B, 0.81 against `fn_801016E8`).
- 409 unmatched functions (626,368 B) score below 0.1 against every matched function.

The repeated code has already been matched. Twins are a check worth one call before
drafting, not a lane.

## Measurements

On `74ff9ce4` (star, warm page cache):

| | Before | After |
|---|---:|---|
| Commands to get a function's unit, objdiff %, callers, data references and park | 5 (symbols, splits, report, asm grep, plan) | 1 `lookup` |
| Load | n/a | 3.1 s (4,315 functions, 372 `.s` files) |
| `lookup` | 108 ms cold `ls1_lookup_symbol.py` (symbols, Mac TSVs, call graph) | 3.9 ms in session |
| No-change freshness check | n/a | 3.9 ms |
| `twins near=true` | n/a | about 97 ms |
| Functions to re-read after a rebuild | unknown | `changes_since` |
