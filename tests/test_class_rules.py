"""Class-driven rewrites stay local, bounded and deterministic; replay's beam records them."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import class_rules as cr
from tools import replay_candidates as replay

SOURCE = """s32 g(s32);
s32 f(struct p_s* p)
{
    s32 end = p->bufferEnd;
    s32 read;
    read = g(p->a + 1);
    {
        s32 left = p->x;
        p->bufferStart = end + 1;
        p->bufferEnd = end + read;
    }
    if (!read) return 0;
    return read << 2;
}
"""


def lines_of(text):
    return text.splitlines(keepends=True)


def line_no(text, needle):
    return next(i for i, line in enumerate(text.splitlines(), 1) if needle in line)


def labels(rule, window, text=SOURCE):
    return [label for label, _ in rule(lines_of(text), window)]


class RuleTests(unittest.TestCase):
    def test_swap_statements_only_touches_the_window(self):
        store = line_no(SOURCE, "p->bufferEnd = end + read")
        out = dict(cr.swap_statements(lines_of(SOURCE), {store}))
        self.assertEqual(list(out), [f"swap statements {store - 1}/{store}"])
        changed = "".join(out[f"swap statements {store - 1}/{store}"])
        self.assertLess(changed.index("bufferEnd = end"), changed.index("bufferStart = end"))
        # Declarations and control lines never move.
        self.assertEqual(labels(cr.swap_statements, {line_no(SOURCE, "if (!read)")}), [])

    def test_move_statement_needs_a_run_of_plain_statements(self):
        self.assertEqual(labels(cr.move_statement, {line_no(SOURCE, "bufferEnd = end")}), [])

    def test_swap_declarations_requires_a_window_name(self):
        read_use = line_no(SOURCE, "p->bufferEnd = end + read")
        self.assertEqual(labels(cr.swap_declarations, {read_use}), ["swap declarations 4/5"])
        self.assertEqual(labels(cr.swap_declarations, {line_no(SOURCE, "return read <<")}),
                         ["swap declarations 4/5"])

    def test_operand_and_constant_rules(self):
        store = line_no(SOURCE, "p->bufferEnd = end + read")
        (_, out), *_ = cr.swap_operands(lines_of(SOURCE), {store})
        self.assertIn("p->bufferEnd = read + end;", "".join(out))
        shift = line_no(SOURCE, "return read << 2")
        (_, out), = cr.shift_multiply(lines_of(SOURCE), {shift})
        self.assertIn("return read * 4;", "".join(out))
        test = line_no(SOURCE, "if (!read)")
        (_, out), = cr.not_zero(lines_of(SOURCE), {test})
        self.assertIn("if (read == 0) return 0;", "".join(out))

    def test_flip_sign_and_split_initializer(self):
        store = line_no(SOURCE, "p->bufferEnd = end + read")
        flips = dict(cr.flip_sign(lines_of(SOURCE), {store}))
        self.assertIn("u32 end = p->bufferEnd;", "".join(flips["flip sign end"]))
        self.assertIn("u32 read;", "".join(flips["flip sign read"]))
        self.assertEqual(labels(cr.split_initializer, {store}), [])  # `end` has a following decl

    def test_flatten_block_hoists_declarations(self):
        store = line_no(SOURCE, "p->bufferEnd = end + read")
        (label, out), = cr.flatten_block(lines_of(SOURCE), {store})
        text = "".join(out)
        self.assertEqual(text.count("{"), SOURCE.count("{") - 1)
        self.assertIn("    s32 read;\n    s32 left;\n", text)
        self.assertIn("left = p->x;", text)

    def test_inline_temporary_skips_written_locals(self):
        source = "void f(s32* q)\n{\n    s32 t = q[1];\n    q[0] = t;\n}\n"
        (_, out), = cr.inline_temporary(lines_of(source), {4})
        self.assertIn("q[0] = (q[1]);", "".join(out))
        written = "void f(s32* q)\n{\n    s32 t = q[1];\n    t = 2;\n}\n"
        self.assertEqual(list(cr.inline_temporary(lines_of(written), {4})), [])

    def test_candidates_are_capped_deduped_and_class_keyed(self):
        store = line_no(SOURCE, "p->bufferEnd = end + read")
        diag = cr.Diagnosis(classes=["scheduling", "reloc"], lines={store})
        first = list(cr.candidates(SOURCE, diag))
        self.assertEqual(first, list(cr.candidates(SOURCE, diag)))  # deterministic
        self.assertEqual(len({text for *_, text in first}), len(first))
        self.assertTrue(all(k == "scheduling" for k, *_ in first))
        self.assertLessEqual(len(list(cr.candidates(SOURCE, diag, rule_cap=1, step_cap=2))), 2)
        self.assertEqual(list(cr.candidates(SOURCE, cr.Diagnosis(classes=["scheduling"]))), [])
        self.assertEqual(list(cr.candidates(SOURCE, cr.Diagnosis(classes=["abi"], lines={store}))), [])

    def test_diagnosis_cache_key_covers_the_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            calls = []

            def fake(text, name, unit):
                calls.append(text)
                return cr.Diagnosis(classes=["register"], lines={3}, exact=4, abstain=False)

            with mock.patch.object(cr, "_diagnose", side_effect=fake):
                first = cr.diagnose(SOURCE, "f", Path("u.c"), cache)
                again = cr.diagnose(SOURCE, "f", Path("u.c"), cache)
                self.assertFalse(first.cached)
                self.assertTrue(again.cached)
                self.assertEqual(again.lines, {3})
                # Two functions in one unit text never share an entry.
                self.assertFalse(cr.diagnose(SOURCE, "g", Path("u.c"), cache).cached)
                with mock.patch.object(cr, "_tool_hash", return_value="changed"):
                    self.assertFalse(cr.diagnose(SOURCE, "f", Path("u.c"), cache).cached)
            self.assertEqual(len(calls), 3)


class BeamTests(unittest.TestCase):
    """The replay beam scores class rewrites, keeps lineage and per-rule statistics."""

    def run_replay(self, rules, match_on=None, budget=20):
        store = line_no(SOURCE, "p->bufferEnd = end + read")
        scored = []

        def scorer(text, index, context):
            scored.append(context)
            exact = 10 if text == SOURCE else 9
            if match_on and match_on in text:
                return dict(verdict="MATCH", score=[0], exact_insns=12, target_insns=12)
            return dict(verdict="MISMATCH", score=[1, -exact], exact_insns=exact, target_insns=12)

        def diagnoser(text):
            return cr.Diagnosis(classes=["scheduling"], lines={store}, exact=10, abstain=False)

        with tempfile.TemporaryDirectory() as tmp:
            result = replay.replay([("seed.c", SOURCE)], "f", scorer, Path(tmp), budget,
                                   rules=rules, diagnoser=diagnoser)
            saved = json.loads((Path(tmp) / "report.json").read_text())
        return result, saved, scored

    def test_class_beam_records_rules_and_stops_on_match(self):
        result, saved, scored = self.run_replay("class", match_on="p->bufferEnd = read + end")
        self.assertEqual(saved["rules"], "class")
        last = result["attempts"][-1]
        self.assertEqual(last["verdict"], "MATCH")
        self.assertEqual((last["rule"], last["rule_class"], last["parent"]),
                         ("swap operands", "scheduling", 1))
        self.assertEqual(scored[-1]["LSW1_BENCH_RULE_CLASS"], "scheduling")
        stats = result["rule_stats"]
        self.assertEqual(stats["swap operands"]["wins"], 1)
        self.assertEqual(stats["diagnose"]["compiler_calls"], 1)
        self.assertEqual(sum(row["attempts"] for name, row in stats.items() if name != "diagnose"),
                         len(result["attempts"]))

    def test_worse_children_end_the_beam_within_budget(self):
        result, _, _ = self.run_replay("class")
        self.assertLessEqual(len(result["attempts"]), 20)
        self.assertEqual(result["rule_stats"]["diagnose"]["attempts"], 1)  # no child kept
        self.assertEqual(result["best"], 1)

    def test_baseline_mode_never_diagnoses(self):
        result, _, _ = self.run_replay("baseline")
        self.assertNotIn("diagnose", result["rule_stats"])


if __name__ == "__main__":
    unittest.main()
