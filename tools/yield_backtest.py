#!/usr/bin/env python3
"""Replay the order of each archived run's attempted functions with only earlier history."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import next_target
import target_yield


def replay(runs, rows):
    """ROWS is the default order from retail metadata, with no current eligibility filters."""
    results = []
    for run in sorted(runs, key=lambda r: r.start):
        cohort = [r for r in rows if r["name"] in run.attempts]
        if not cohort:
            continue
        # Never fit on a partial outcome from a concurrent or tied run.
        earlier = [r for r in runs if r.end < run.start]
        model = target_yield.Model(earlier)
        scores = target_yield.prior_scores(earlier)

        def key(row):
            ratio, mismatch, _ = scores.get((row["name"], row["size"]), (None, "unknown", 0))
            return -model.estimate(row["size"], ratio, mismatch)["rank_bpm"]

        ranked = sorted(cohort, key=key)
        positions = {r["name"]: i for i, r in enumerate(ranked, 1)}
        converted = [(r["size"], i, positions[r["name"]]) for i, r in enumerate(cohort, 1)
                     if run.attempts[r["name"]].converted]
        results.append(converted)
    return results


def compare(runs, rows, k):
    results = replay(runs, rows)
    ranks = [r for run in results for r in run]
    out = dict(logs=len(runs), ranked_runs=len(results), conversions=len(ranks),
               omitted=sum(a.converted for run in runs for a in run.attempts.values()) - len(ranks),
               bytes=sum(r[0] for r in ranks), k=k)
    totals = []
    for col, method in enumerate(("default", "yield"), 1):
        top = [sum(r[0] for r in run if r[col] <= k) for run in results]
        out[method] = dict(top_bytes=sum(top), mean_rank=mean(r[col] for r in ranks) if ranks else None)
        totals.append(top)
    out["better_runs"] = sum(b > a for a, b in zip(*totals))
    out["worse_runs"] = sum(b < a for a, b in zip(*totals))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--top", type=int, default=5, metavar="K")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.top < 1:
        ap.error("--top must be positive")
    runs = target_yield.sessions({n: size for n, _, size in next_target.read_symbols()}, cache_only=True)
    names = {name for run in runs for name in run.attempts}
    try:
        rows, _ = next_target.collect(max_size=0x100000, names=names)
    except next_target.TargetError as exc:
        ap.error(str(exc))
    out = compare(runs, rows, args.top)
    if args.json:
        print(json.dumps(out, indent=2))
        return
    print(f"{out['ranked_runs']}/{out['logs']} cached runs with rankable attempts, "
          f"{out['conversions']} conversions ({out['bytes']:,} B), {out['omitted']} conversions outside scope")
    for method in ("default", "yield"):
        m = out[method]
        avg = "-" if m["mean_rank"] is None else f"{m['mean_rank']:.2f}"
        print(f"{method:8} top {args.top}: {m['top_bytes']:,} converted B, mean conversion rank {avg}")
    print(f"Yield top {args.top} improved {out['better_runs']} runs and lost bytes in {out['worse_runs']}.")
    print("Within attempted sets only. No historical eligibility, parks, sweep or ledger snapshots.")


if __name__ == "__main__":
    main()
