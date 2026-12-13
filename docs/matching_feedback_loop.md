# Matching feedback loop

This plan covers the work to raise newly retail-verified and promoted bytes per active
hour. Each milestone names its commands, the outcome it measured and what it cannot show.
The [workflow metrics](workflow_metrics.md) define the event fields used here.

## Starting point

Two earlier Astra runs (2026-12-11):

- 4,968 strict / 3,164 counted bytes in 29m53.
- 1,428 strict and counted bytes in 29m58.

Neither run promoted a complete unit. The second run's log had 6 score events and a null
first match, despite 3 wins and 178 replay hypotheses on one parked function. Replay
recovered 5 of 9 failed seeds but produced no fresh automatic win.

## M1. Instrumentation

Status: done (this branch).

- **Fix.** `score_fn.py --no-queue` had suppressed the bench event as well as the queue
  write. Every automatic caller passes that flag: replay, variant and order search, sweep,
  retry triage, permuter setup and the kickoff probes. Logging is now separate from the
  queue (`--no-bench` and `LSW1_BENCH_OFF` turn it off).
- **New fields.** Events carry an id, a source hash, compiler, phases, lineage (seed,
  parent, transform, origin), exit code and error stage. Sweep cache hits log `cache`
  events. `sprint_finish.py` logs a `verify` event with provenance for each function.
  Hillclimb's no-candidate path logs too.
- **Run summary.** It dedupes by id. It counts compiler calls apart from cache hits, gives
  the first match with its source and transform, and has a per-function table with
  abandoned time. Tokens read `unknown` unless provider usage was imported.
- **Reconciliation.** `sprint_bench.py reconcile` pairs the log with replay `report.json`
  hashes and hillclimb ledger hashes.

Outcome, from the same command (`replay_candidates.py fn_8000606C auto/nucore/nufpar
--limit 4`) under an open run:

| | Attempts in report.json | Score events | Reconcile |
|---|---|---|---|
| Before | 3 | 0 | n/a |
| After | 3 | 3 (1 MISMATCH 87/91, 2 compile errors) | 3/3 paired |

The tests also caught three test modules that wrote into an open run once `--no-queue`
stopped hiding them. They now set `LSW1_BENCH_OFF`.

Limitations:

- Logs before 2026-12-12 stay incomplete.
- Active time is attributed to the function whose event ends a gap. Reading, thinking and
  tool work between scores are charged to the next score.
- Concurrent appends rely on `flock`. Tested with 4 processes × 200 events.

## M2. PPC mismatch classification

Status: done (#428).

`tools/mismatch_classify.py` aligns target and candidate instructions and finds the first
meaningful divergence. It names one class: scheduling, register, width/signedness, operand
order, branch shape, constant, stack, ABI or semantic/unknown. It abstains when evidence
conflicts. `score_fn.py` adds the class to each score event as `mismatch_class`. The class
is diagnosis only; acceptance stays with the strict verifier. The hand check is in
[C matching](code_matching_workflow.md#mismatch-classes): 10 right, 0 wrong, 2 abstentions.

## M3. Class-driven transforms

Status: done; no conversions yet (see M5).

`tools/class_rules.py` compiles a full-unit candidate once with ProDG `-gstabs`, verifies
and classifies it, and maps the candidate side of the first two windows to source lines.
Each class selects deterministic rewrites of those lines, their neighbours or the locals
used on them:

- statement swaps and moves
- declaration swaps
- block flattening and initializer splits
- operand swaps and mirrored relations
- sign flips and casts
- `!x` against `x == 0`
- shift against multiply

Each rule yields at most 8 rewrites and a step at most 32. ABI, relocation and
semantic/unknown windows get no rule and are recorded as such. Diagnoses are cached under
`work/replay/.diagnose-cache`, keyed by text, unit path and the hashes of the classifier,
verifier, stabs reader and rule tools.

`replay_candidates.py --rules class` runs a beam over the scored seeds: depth 3, the two
best children per level that are no worse than their parent. `--rules both` then runs the
baseline variants with what budget is left; `baseline` (the default) is the old one-level
expansion. Each attempt carries its rule, class and parent, and the bench event carries
`rule_class`. `report.json` adds `rule_stats`: attempts, compiler calls, errors,
improvements, wins and seconds for each rule and for the diagnosis compiles. Nothing is
applied: `best.c` is a candidate for `score_fn.py --apply` and strict verification.

    python3 tools/class_rules.py NAME UNIT --seed FILE     # diagnosis and rewrites, no scoring
    python3 tools/replay_candidates.py NAME UNIT --seed FILE --rules class --limit 64

## M4. Selection

`next_target.py --rank yield` ranks by expected verified bytes per minute, using measured
conversion by class and size. `tools/promotion_deps.py` lists what each unit still needs
before it can promote.

## M5. Evaluation

### Seeds

Each seed is a hillclimb ledger's full-unit text, not a body spliced into today's unit. A
splice loses the ledger's helper edits: the nufpar seeds fell from 89 and 291 to 87 and
288, and two others stopped compiling. Every seed reproduces its ledger exact count.
Hashes are the first 16 hex digits of SHA-256.

| Set | Function | Unit | Hash | Seed |
|---|---|---|---|---:|
| dev | fn_8000606C | nucore/nufpar | eeea8ba2ba49911f | 89/91 |
| dev | fn_80006398 | nucore/nufpar | e6125e5a02ee4ddd | 291/294 |
| dev | fn_80052590 | gamelib/terrain | 04463c23fe0dc80b | 454/455 |
| dev | fn_800CB8F0 | game/levels_3 | 17146ff7d1cb91ec | 284/287 |
| held-out | NuGCutSceneSysPostBackgroundLoad | gamelib/gcutscn | 2389da904552a25a | 18/19 |
| held-out | fn_8003A878 | gamelib/gcutscn | 2af2b106b8c9e3e3 | 133/135 |
| held-out | NuSpecialFind | nu3d/nuspecial | 2dbe93fdd859faf2 | 100/101 |
| held-out | fn_80012C44 | nu3d/nuspecial | 2dbe93fdd859faf2 | 45/47 |
| held-out | fn_800456D8 | nusound3/ngc/NGCSound | 8d02361795802b15 | 62/63 |
| held-out | fn_800902C0 | characters/apiobject | 98532c792080caa4 | 350/351 |
| held-out | fn_8010859C | game/obstacle | 5f65b8435fc6899f | 87/89 |

The held-out units share no unit or family with the dev set. fn_800B3980 was dropped
because `game/levels` is the dev unit's family. fn_80012C44, fn_800902C0 and fn_8010859C
have since matched in `src/`. Their seeds predate those solutions, and the rules read only
the seed, so these three measure conversion against a known answer.

### Equal-budget comparison

Budget: 64 scored texts per function. ProDG 3.9.3 in process, about 40 ms per compile.
Diagnosis cache cleared before each set.

| Set | Rules | Scored | Diagnosis compiles | Seconds | Exact gains | Strict matches |
|---|---|---:|---:|---:|---:|---:|
| dev | baseline | 4 | 0 | 1.0 | 0 | 0 |
| dev | class | 192 | 19 | 35.4 | 0 | 0 |
| held-out | baseline | 7 | 0 | 1.7 | 0 | 0 |
| held-out | class | 95 | 14 | 13.6 | 0 | 0 |

The baseline variants generate nothing for any of these 11 seeds; each run scores only the
seed. The class beam runs 1 to 64 rewrites per seed, with no compile errors. Two of its
rewrites reduce a score without raising an exact count, both on fn_800CB8F0: `move statement 10134 by +2` fixes the first of its two windows
(score `[1, 6, 0, -284, 0]` to `[1, 5, 0, -284, 0]`).

| Rule | Attempts | Improvements | Seconds |
|---|---:|---:|---:|
| move statement | 124 | 2 | 20.4 |
| swap statements | 97 | 0 | 13.7 |
| swap declarations | 26 | 0 | 3.9 |
| swap operands | 27 | 0 | 2.0 |
| flatten block | 1 | 0 | 0.0 |
| split initializer | 1 | 0 | 0.0 |

### What the misses show

- **nufpar** (fn_8000606C, fn_80006398): the target tests the `NuFileRead` result
  (`cmpwi r3, 0`) before the two buffer stores. The ledger helper delays it. The older
  spliced helper puts it early only because the sum reuses r3. Rewriting the block, the
  test's position, a flag, a comma expression or an unsigned `read` gave no gain.
- **fn_80052590**: `li r29, 1` is hoisted eight places. A helper returning 1, `|=`, and
  an assignment inside the `unk35` store each place it as early or earlier (453/455 at
  best by hand). The target places it after the volatile `norm.z` store.
- **fn_800CB8F0**: after the rule fix, the remaining window orders `mr r3, r31` before the
  `lbl_80409080` store. A 180 s permuter burst on the rule's best candidate scored 240
  against the base's 420 by removing the `var_r29 = 0` default on one path. That changes
  behaviour, so it was rejected. Next hypothesis: the case `0x7C` default-store placement.
- **Solved held-out seeds**: the known answers are semantic or structural.
  - fn_80012C44 needs 3 missing constant arguments to an inlined call; the classifier
    abstains on its window.
  - fn_800902C0 needs a dot-product restructure.
  - fn_8010859C needs `register asm("r3")` and an `asm` barrier.

  No bounded local rewrite reaches any of them.

Confounds: 11 seeds, all parked after earlier search, so they are the plateau cases. Rule
development used the dev seeds. The baseline has no generator for them, so the comparison
shows coverage, not a conversion-rate difference.

Raw logs, seeds, run reports and permuter outputs stay in `~/.cache/lsw1/feedback-loop/`
and `work/`.
