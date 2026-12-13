"""Named score evidence for target selection and promotion diagnostics."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan
import shared_work
import target_yield


@dataclass
class Score:
    size: int
    unit: str
    ratio: float | None = None
    source: str = "-"
    stamp: float = 0
    mismatch: str = "unknown"
    fuzzy: float | None = None

    def add(self, ratio, source, stamp=0):
        if ratio is None or not 0 <= ratio <= 1:
            return
        self.stamp = max(self.stamp, stamp)
        if self.ratio is None or ratio > self.ratio:
            self.ratio, self.source = ratio, source

    def fields(self):
        if self.ratio is None and self.fuzzy is not None:
            return {"ratio": self.fuzzy, "ratio_source": "objdiff proxy"}
        return {"ratio": self.ratio, "ratio_source": self.source}


def load_scores(report, runs):
    scores = {}
    prior = target_yield.prior_scores(runs)
    for unit in report["units"]:
        for f in unit.get("functions", []):
            name = f["name"]
            s = Score(int(f["size"]), unit["name"].removeprefix("main/"))
            if f.get("fuzzy_match_percent") is not None:
                s.fuzzy = f["fuzzy_match_percent"] / 100
            ratio, s.mismatch, stamp = prior.get((name, s.size), (None, "unknown", 0))
            s.add(ratio, "bench", stamp)
            scores[name] = s

    # Raw content-addressed score blobs lack a function name. Only join named results.
    local = Path(os.environ.get("LSW1_SWEEP_DIR") or plan.ROOT / "work/sweep")
    cache = Path(os.environ.get("LSW1_SWEEP_CACHE") or Path.home() / ".cache/lsw1/sweep")
    for path in (local / "results.json", shared_work.shared_work() / "sweep/results.json",
                 cache / "results.json", plan.ROOT / "progress/sweep.json"):
        try:
            data = json.loads(path.read_text())
            stamp = path.stat().st_mtime
            if isinstance(data, dict):
                stamp = datetime.fromisoformat(data["swept_at"]).timestamp()
                data = data["rows"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        for row in data:
            if row.get("verdict") in ("MISMATCH", "MATCH"):
                add_row(scores, row, "sweep", stamp)

    for path in shared_work.ledger_dir().glob("*/*.json"):
        try:
            d = json.loads(path.read_text())
            r = d.get("report") or {}
            stamp = datetime.fromisoformat(d["timestamp"]).timestamp() if d.get("timestamp") else 0
            add_row(scores, dict(name=d["function"], unit=d["unit"], exact=r.get("exact_insns"),
                                 target=r.get("target_insns")), "ledger", stamp)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return scores


def add_row(scores, row, source, stamp):
    s = scores.get(row.get("name"))
    if not s or row.get("unit") != s.unit:
        return
    exact, total = row.get("exact"), row.get("target")
    if total and total * 4 == s.size and exact is not None:
        s.add(exact / total, source, stamp)
    elif not total and row.get("size") == s.size:
        s.add(row.get("closeness"), source, stamp)


def park_dates(rows):
    """Existing rows have no date field. A retry edits the reason in place."""
    dates = {}
    blame = plan.git("blame", "--line-porcelain", "--", "config/plan.toml") or ""
    name = None
    for line in blame.splitlines():
        if line.startswith("committer-time "):
            stamp = int(line.split()[1])
        elif line.startswith('\tfunction = "'):
            name = line.split('"')[1]
        elif line.startswith("\treason = ") and name:
            dates[name] = stamp
            name = None
    for row in rows:
        explicit = row.get("date") or row.get("parked_at")
        if explicit:
            dates[row["function"]] = datetime.fromisoformat(str(explicit)).timestamp()
    return dates


def park_states(parked, scores):
    dates = park_dates(parked)
    tooling = int(plan.git("log", "-1", "--format=%ct", "--", "tools/sweep.py", "tools/sweep_repairs",
                           "tools/score_fn.py", "tools/draft_fn.py", "tools/variant_search.py",
                           "tools/order_search.py", "tools/replay_candidates.py", "tools/patches") or 0)
    result = {}
    for row in parked:
        name = row["function"]
        if name in scores:
            stamp = dates.get(name)
            newer = max(tooling, scores[name].stamp)
            result[name] = "stale" if stamp and newer > stamp else "parked"
    return result
