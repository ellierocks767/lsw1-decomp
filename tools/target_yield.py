"""Estimate new strict score conversions from one observation per function and run."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflow_metrics as metrics

PRIOR_WEIGHT = 8
MIN_MINUTES = 1.0


@dataclass
class Attempt:
    size: int
    ratio: float | None
    mismatch: str
    recheck: bool
    minutes: float = 0
    matched: bool = False
    best: float | None = None
    last_class: str = "unknown"
    class_time: float = 0
    last_score: float = 0

    @property
    def converted(self):
        return self.matched and not self.recheck


@dataclass
class Session:
    start: float
    end: float
    attempts: dict[str, Attempt]


def session(events, sizes) -> Session:
    """Charge each idle-capped gap to the next score, through the first strict MATCH."""
    start = next(e["t"] for e in events if e["kind"] == "start")
    previous = start
    attempts = {}
    for event in sorted(events, key=lambda e: e["t"]):
        if event["t"] < start:
            continue
        gap = min(metrics.IDLE_CAP, event["t"] - previous)
        previous = event["t"]
        if not metrics.real_score(event):
            continue
        name = event["name"]
        target = event.get("target") or 0
        size = target * 4
        exact = event.get("exact")
        ratio = exact / target if target and exact is not None and 0 <= exact <= target else None
        mismatch = event.get("mismatch_class") or event.get("class") or "unknown"
        match = event.get("verdict") == "MATCH"
        if name not in attempts:
            attempts[name] = Attempt(size or sizes.get(name, 0), ratio, mismatch, match)
        a = attempts[name]
        if not a.matched:
            a.minutes += gap / 60
            a.matched = match
        if size:
            a.size = size
        if ratio is not None and (a.best is None or ratio > a.best):
            a.best = ratio
        if mismatch != "unknown":
            a.last_class = mismatch
            a.class_time = event["t"]
        a.last_score = event["t"]
    return Session(start, previous, attempts)


def sessions(sizes, cache_only=False):
    paths = metrics.log_paths(roots=[] if cache_only else None)
    return [session(events, sizes) for events in metrics.load_runs(paths).values()]


def bucket(size, ratio, mismatch):
    length = "small" if size <= 256 else "medium" if size <= 1024 else "large"
    band = ("unknown" if ratio is None else "90+" if ratio >= .9 else "75-90" if ratio >= .75
            else "50-75" if ratio >= .5 else "<50")
    return length, band, mismatch


class Model:
    def __init__(self, runs):
        self.counts = Counter()
        self.times = defaultdict(list)
        self.size_times = defaultdict(list)
        self.all_times = []
        for run in runs:
            for a in run.attempts.values():
                if a.recheck or not a.size:
                    continue
                key = bucket(a.size, a.ratio, a.mismatch)
                self.counts[key] += 1
                if a.converted:
                    self.times[key].append(a.minutes)
                    self.size_times[key[0]].append(a.minutes)
                    self.all_times.append(a.minutes)
        # Laplace smoothing keeps both Beta parameters positive, even on a cold start.
        self.total = sum(self.counts.values())
        self.rate = (len(self.all_times) + 1) / (self.total + 2)

    def estimate(self, size, ratio, mismatch, park="-"):
        key = bucket(size, ratio, mismatch)
        n, wins = self.counts[key], self.times[key]
        p = (len(wins) + PRIOR_WEIGHT * self.rate) / (n + PRIOR_WEIGHT)
        basis = "bucket + global" if n else "global" if self.total else "cold prior"
        if len(wins) >= 3:
            times, source = wins, "bucket"
        elif len(self.size_times[key[0]]) >= 3:
            times, source = self.size_times[key[0]], "size"
        else:
            times, source = self.all_times, "global" if self.all_times else "cold 15 min"
        minutes = max(MIN_MINUTES, median(times) if times else 15)
        expected = p * size / minutes
        penalty = {"parked": .25, "stale": .75, "-": 1}[park]
        why = f"P {basis}, time {source}"
        if penalty != 1:
            why += f", rank ×{penalty}"
        return dict(p=p, n=n, conversions=len(wins), minutes=minutes, expected_bpm=expected,
                    rank_bpm=expected * penalty, park=park, bucket=key, why=why)


def prior_scores(runs):
    """Best scored ratio and latest known class, keyed by symbol and retail size."""
    scores = {}
    class_times = {}
    for run in runs:
        for name, a in run.attempts.items():
            key = name, a.size
            best, mismatch, stamp = scores.get(key, (None, "unknown", 0))
            if a.best is not None and (best is None or a.best > best):
                best = a.best
            if a.last_class != "unknown" and a.class_time >= class_times.get(key, 0):
                mismatch = a.last_class
                class_times[key] = a.class_time
            scores[key] = best, mismatch, max(stamp, a.last_score)
    return scores
