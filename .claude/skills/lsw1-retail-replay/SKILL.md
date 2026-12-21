---
name: lsw1-retail-replay
description: Benchmark LSW1 retail scoring, sweeps and compiler changes for throughput, coverage and strict-score parity.
---

# LSW1 retail replay

Use a dedicated LSW1 worktree. Read its `docs/development_workflow.md` for checks, `docs/matching_quickstart.md` for shared build setup, and `docs/workflow_gaps.md` for prior replay commands, seed hashes, and baselines. Use `tools/workflow_metrics.py` for existing sprint logs and preserve raw retail inputs and reports in local ignored storage.

- Recover the exact seeds and record hashes, base commit, flags, jobs, toolchain, and cache state. Separate artifact setup from the timed workload. Run through the normal CLI and record which path actually executed.
- Start with a bounded sample and an elapsed-time cap. Write each completed baseline and test run to a separate local file. Before launching more work, check result files and child progress. Reuse a completed cold baseline when its inputs and cache state match.
- Compare fixed candidate lists for parity and equal wall-clock budgets for throughput. Record stages, candidate median and p95, errors, distinct full-unit outputs, best strict score, new verified bytes, and any lost coverage. Report the hash's scope and distinguish provisional results from full-unit scores. Keep failed and timed-out attempts in the results.
- For lane rankings, join the full `sweep.py --all` classification to every unmatched function in the same build. Classes overlap. Use `plan.py --validate` to reconcile exclusive code and data totals, and time the full batch including rollbacks.
- For cache changes, replay invalidation and compare against the uncached oracle. For screening changes, audit missed outcomes against full-unit scores. Record what the evidence supports about the default and use the project's strict verifier for acceptance.
