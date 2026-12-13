import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools import next_target as nt
from tools import target_scores as scores
from tools import target_yield as ty
from tools import yield_backtest as bt


def score(t, name, exact, verdict="MISMATCH", **extra):
    return dict(t=t, kind="score", name=name, exact=exact, target=100, verdict=verdict) | extra


def run_at(t, *events):
    return ty.session([dict(t=t, kind="start"), *events], {})


class BenchTests(unittest.TestCase):
    def test_count_once_from_start_bucket_and_charge_interleaved_active_gaps(self):
        run = run_at(0, score(60, "a", 90, **{"class": "frame"}), score(120, "b", 40),
                     score(240, "a", 96), score(300, "a", 100, "MATCH"),
                     score(360, "a", 100, "MATCH"), score(400, "recheck", 100, "MATCH"),
                     score(4000, "b", 100, "MATCH"), score(4050, "c", 98))
        self.assertEqual(run.attempts["a"].minutes, 4)
        self.assertEqual(run.attempts["b"].minutes, 16)
        model = ty.Model([run])
        self.assertEqual(model.total, 3)
        self.assertEqual(model.rate, 3 / 5)
        estimate = model.estimate(400, .94, "frame")
        self.assertEqual(estimate["n"], 1)
        self.assertAlmostEqual(estimate["p"], (1 + ty.PRIOR_WEIGHT * .6) / (1 + ty.PRIOR_WEIGHT))
        self.assertEqual(estimate["minutes"], 10)
        self.assertIn("time global", estimate["why"])
        unseen = model.estimate(400, .94, "reloc")
        self.assertEqual(unseen["n"], 0)
        self.assertEqual(unseen["p"], model.rate)
        self.assertAlmostEqual(unseen["expected_bpm"], 24)

    def test_cache_discovery_and_error_starts(self):
        events = [dict(kind="start", run_id="test", t=1),
                  score(2, "bad", 0, "ERROR", target=0),
                  score(3, "stub", 0, "MATCH", target=0), score(5, "bad", 100, "MATCH")]
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "bench/events"
            cache.mkdir(parents=True)
            (cache / "test.jsonl").write_text("\n".join(map(json.dumps, events)))
            with mock.patch.dict("os.environ", LSW1_CACHE=tmp):
                run, = ty.sessions({}, cache_only=True)
        self.assertEqual(list(run.attempts), ["bad"])
        result = ty.Model([run]).estimate(400, None, "unknown")
        self.assertEqual(result["conversions"], 1)
        self.assertEqual(result["minutes"], ty.MIN_MINUTES)

    def test_bucket_time_median_and_size_fallback(self):
        runs = [run_at(0, score(1, "f", 80), score(t * 60, "f", 100, "MATCH")) for t in (2, 3, 9)]
        model = ty.Model(runs)
        self.assertEqual(model.estimate(400, .8, "unknown")["minutes"], 3)
        self.assertIn("time bucket", model.estimate(400, .8, "unknown")["why"])
        self.assertIn("time size", model.estimate(400, .8, "frame")["why"])
        self.assertIn("cold", ty.Model([]).estimate(4, None, "unknown")["why"])

    def test_backtest_does_not_learn_from_test_or_overlapping_run(self):
        rows = [dict(name=n, size=400) for n in ("a", "b")]
        concurrent = run_at(0, score(2, "b", 96), score(11, "b", 100, "MATCH"))
        current = run_at(10, score(12, "b", 96), score(14, "b", 100, "MATCH"), score(16, "a", 3))
        self.assertEqual(bt.replay([current, concurrent], rows)[1], [(400, 2, 2)])
        # A completed earlier session can affect both the fit and starting evidence.
        earlier = run_at(0, score(2, "b", 96), score(9, "b", 100, "MATCH"))
        out = bt.compare([current, earlier], rows, 1)
        self.assertEqual(out["default"]["top_bytes"], 400)
        self.assertEqual(out["yield"]["top_bytes"], 800)
        self.assertEqual(out["better_runs"], 1)


class RankingTests(unittest.TestCase):
    def test_park_penalties_and_order(self):
        sizes = {"parked": 400, "free": 200, "stale": 400, "counted": 800}
        rows = [dict(name=n, size=s, unit="u") for n, s in sizes.items()]
        known = {n: scores.Score(s, "u") for n, s in sizes.items()}
        known["counted"].fuzzy = 1
        ranked = nt.rank_yield(rows, known, {"parked": "parked", "stale": "stale"}, ty.Model([]))
        self.assertEqual([r["name"] for r in ranked], ["stale", "free", "parked"])
        self.assertEqual(ranked[0]["expected_bpm"], ranked[2]["expected_bpm"])

    def test_ownership_including_claimed_park_and_sprint_pr(self):
        rows = [dict(name=n, unit=n, claimed=n == "local") for n in
                ("mine", "local", "sprint", "plan", "park", "whole", "strict", "free")]
        items = [dict(id="other", whole_units=False, functions=["plan"], parked=["park"]),
                 dict(id="unit", whole_units=True, units=["whole"], functions=[])]
        claims = {k: {"mine": k == "mine"} for k in ("mine", "other", "unit", "strict-only-strict")}
        state = dict(stages=[dict(items=items)], claims=dict(items=claims))
        with mock.patch.object(nt, "sprint_branches", return_value={"sprint"}):
            eligible = nt.free_targets(rows, state, nt.owned_units(rows))
        self.assertEqual([r["name"] for r in eligible], ["mine", "free"])

    def test_stale_if_new_evidence_or_tooling_but_keep_undated_park(self):
        rows = [dict(function=n) for n in ("a", "b", "c", "d")]
        known = {r["function"]: scores.Score(400, "u") for r in rows}
        known["b"].stamp = 200
        blame = 'committer-time 10\n\tfunction = "a"\ncommitter-time 12\n\treason = "x"'
        rows[1]["date"] = rows[2]["date"] = "1970-01-01T00:02:00Z"
        with mock.patch.object(scores.plan, "git", side_effect=[blame, "100"]):
            self.assertEqual(scores.park_states(rows, known),
                             dict(a="stale", b="stale", c="parked", d="parked"))

    def test_exact_beats_proxy_and_wrong_size_or_unit_is_ignored(self):
        report = {"units": [dict(name="main/u", functions=[
            dict(name=n, size="400", fuzzy_match_percent=99) for n in ("a", "b", "c")])]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "sweep"
            ledger = root / "hillclimb/key"
            cache.mkdir()
            ledger.mkdir(parents=True)
            rows = [dict(name="a", unit="u", verdict="MISMATCH", exact=60, target=100),
                    dict(name="c", unit="other", verdict="MISMATCH", exact=100, target=100),
                    dict(name="c", unit="u", verdict="MISMATCH", exact=10, target=10)]
            (cache / "results.json").write_text(json.dumps(rows))
            (ledger / "1.json").write_text(json.dumps(dict(function="a", unit="u",
                                                           report=dict(exact_insns=75, target_insns=100))))
            with mock.patch.object(scores.plan, "ROOT", root), \
                 mock.patch.object(scores.shared_work, "shared_work", return_value=root), \
                 mock.patch.dict("os.environ", LSW1_SWEEP_CACHE=str(cache), LSW1_SWEEP_DIR=str(cache)):
                known = scores.load_scores(report, [run_at(0, score(1, "b", 50, mismatch_class="reloc"))])
        self.assertEqual(known["a"].fields(), dict(ratio=.75, ratio_source="ledger"))
        self.assertEqual(known["b"].mismatch, "reloc")
        self.assertEqual(known["c"].fields(), dict(ratio=.99, ratio_source="objdiff proxy"))
