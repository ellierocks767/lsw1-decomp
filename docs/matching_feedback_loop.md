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

`tools/mismatch_classify.py` aligns target and candidate instructions and finds the first
meaningful divergence. It names one class: scheduling, register, width/signedness, operand
order, branch shape, constant, stack, ABI or semantic/unknown. It abstains when evidence
conflicts. `score_fn.py` adds the class to each score event. The class is diagnosis only;
acceptance stays with the strict verifier.

## M3. Class-driven transforms

Replay rules are keyed by class. Each rule is a bounded, deterministic source rewrite.
Replay records each rule's wins, compiler calls and seconds. Development targets:

- `fn_80052590` 454/455
- `fn_80006398` 291/294
- `fn_8000606C` 89/91
- `fn_800CB8F0` 284/287

## M4. Selection

`next_target.py --rank yield` ranks by expected verified bytes per minute, using measured
conversion by class and size. `tools/promotion_deps.py` lists what each unit still needs
before it can promote.

## M5. Evaluation

- Freeze authentic pre-solution seeds into development and held-out sets of disjoint
  function families. Record their hashes and baseline outcomes.
- Compare the baseline and revised replay with equal compiler and time budgets.
- Run a fresh 30-minute sprint that excludes the development and replay fixtures.

Raw logs and seeds stay in `~/.cache/lsw1/feedback-loop/`.
