"""Reduced units: which bodies go, which stay, and when a reduced score may be used."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import fast_unit as fu
from tools import order_search as osr
from tools import score_fn
from tools import sweep


def reduced(text, name="target"):
    out = fu.reduce_unit(text, name)
    assert out is not None
    return out


class ReduceUnitTests(unittest.TestCase):
    def test_neighbour_bodies_go_and_line_numbers_stay(self):
        text = "int a(int x)\n{\n    return x + 1;\n}\nint target(void)\n{\n    return a(2);\n}\n"
        out, names, after = reduced(text)
        self.assertNotIn("x + 1", out)
        self.assertIn("return a(2);", out)
        self.assertEqual(names, {"a"})
        self.assertFalse(after)
        self.assertEqual(out.count("\n"), text.count("\n"))
        self.assertEqual(out[:out.index("return a(2)")].count("\n"), text[:text.index("return a(2)")].count("\n"))

    def test_bodies_that_reach_outside_themselves_stay(self):
        for body in ("inline int a(void) { return 7; }", "int a(void) { static int n; return n; }",
                     "int a(void) { extern int g; return g; }"):
            out, names, _after = reduced(body + "\nvoid target(void) {}\n")
            self.assertIn(body, out)
            self.assertEqual(names, set())

    def test_static_function_keeps_an_empty_definition(self):
        out, _names, _after = reduced("static int a(void) { return 7; }\nvoid target(void) {}\n")
        self.assertRegex(out, r"static int a\(void\) \{\s*\}")

    def test_implicit_declarations_survive_only_before_the_target(self):
        out, _names, after = reduced("void a(void) { undeclared(1); }\nvoid target(void) {}\n"
                                     "void b(void) { later(1); }\n")
        self.assertIn("undeclared();", out)
        self.assertNotIn("later", out)
        self.assertTrue(after)

    def test_braces_in_literals_and_comments_are_ignored(self):
        text = 'char *a(void) { return "}{"; } /* { */\nvoid target(void) { f(\'{\'); }\n'
        out, names, _after = reduced(text)
        self.assertEqual(names, {"a"})
        self.assertIn("f('{');", out)

    def test_initializers_are_not_functions(self):
        text = "int t[2] = { 1, 2 };\nvoid (*h[])(void) = { target };\nvoid target(void) {}\n"
        self.assertEqual(reduced(text)[0], text)

    def test_unsplittable_text_is_refused(self):
        self.assertIsNone(fu.reduce_unit("void target(void) { {\n", "target"))
        self.assertIsNone(fu.reduce_unit("void other(void) {}\n", "target"))
        self.assertIsNone(fu.reduce_unit("void target(void) {}\nvoid target(void) {}\n", "target"))


class TrustTests(unittest.TestCase):
    def test_workers_share_comparisons_through_the_state_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = fu.Reducer(Path(tmp)), fu.Reducer(Path(tmp))
            self.assertIsNone(second.agrees("k"))
            first.record("k", False)
            self.assertIs(second.agrees("k"), False)
            self.assertIsNone(fu.Reducer().agrees("k"))

    def test_only_equal_reports_are_trusted(self):
        def result(code, exact, codegen="h"):
            return code, {"verdict": "MISMATCH" if code == 1 else "MATCH", "exact_insns": exact,
                          "target_insns": 9}, codegen
        with mock.patch.object(score_fn, "score", side_effect=lambda rep: rep["exact_insns"]):
            agree = score_fn.reports_agree
            self.assertTrue(agree(result(1, 4), result(1, 4)))
            self.assertFalse(agree(result(1, 4), result(1, 5)))
            self.assertFalse(agree(result(1, 4), result(1, 4, "other")))
            self.assertFalse(agree(result(1, 4, None), result(1, 4, None)))
            self.assertFalse(agree(result(1, 9), result(0, 9)))
            self.assertFalse(agree(None, result(1, 4)))
            self.assertTrue(agree(result(3, 9), result(0, 9)))  # both are scored in full

    def test_error_text_ignores_only_the_top_level_note(self):
        self.assertTrue(score_fn.same_errors("a.c:1: bad", "a.c: At top level:\na.c:1: bad"))
        self.assertFalse(score_fn.same_errors("a.c:1: bad", "a.c:2: bad"))


class SearchConfirmationTests(unittest.TestCase):
    def test_disagreement_repeats_the_search_on_the_full_unit(self):
        def run(score):
            rep = score("text", 0)
            return {"best": {"text": "text", "score": rep["score"], "report": rep}, "tried": 1}

        def report(value, code=1):
            return {"verdict": "MISMATCH" if code else "MATCH", "score": value, "returncode": code}
        reducer, full = mock.Mock(return_value=report(5)), mock.Mock(return_value=report(5))
        osr.search_confirmed(run, reducer, full)
        self.assertEqual((reducer.call_count, full.call_count), (1, 1))
        full = mock.Mock(return_value=report(3))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = osr.search_confirmed(run, reducer, full)
        self.assertEqual(result["best"]["score"], 3)
        self.assertIn("repeating the search", out.getvalue())
        full = mock.Mock()
        osr.search_confirmed(run, mock.Mock(return_value=report(0, 0)), full)
        full.assert_not_called()  # a match already came from the full unit


class SweepConfirmationTests(unittest.TestCase):
    def sweep(self, full_exact):
        """(row, reduction setting of each scoring) for a draft the reduced unit scores 3/9."""
        calls = []

        def fake(name, source, body, apply=False):
            calls.append(sweep.REDUCE)
            return {"verdict": "MISMATCH", "exact": 3 if sweep.REDUCE else full_exact, "target": 9,
                    **({"reduced": True} if sweep.REDUCE else {})}

        with mock.patch.object(sweep, "_score", side_effect=fake), \
                mock.patch.object(sweep, "USE_CACHE", False), \
                mock.patch.object(sweep, "best_draft", side_effect=lambda t: (sweep.score("f", "u.c", "b"), "b")), \
                mock.patch.object(sweep, "save_draft", side_effect=lambda t, res, body: res), \
                mock.patch.dict(sweep._SCORES, clear=True):
            row = sweep.sweep_one({"name": "f", "source": "u.c"})
        self.assertTrue(sweep.REDUCE)
        return row, calls

    def test_agreeing_winner_is_kept(self):
        row, calls = self.sweep(3)
        self.assertEqual(row, {"verdict": "MISMATCH", "exact": 3, "target": 9})
        self.assertEqual(calls, [True, False])

    def test_disagreement_sweeps_again_without_reduction(self):
        row, calls = self.sweep(5)
        self.assertEqual(row["exact"], 5)
        self.assertEqual(calls, [True, False, False])


@unittest.skipUnless((score_fn.BUILD / "compilers" / score_fn.PRODG_VERSION / "cc1.exe").is_file(),
                     "needs the ProDG toolchain")
class ReducerCompileTests(unittest.TestCase):
    UNIT = ("#define K 3\n#define GONE 1\n#undef GONE\nint a(int x)\n{\n    return x * K;\n}\n"
            "int target(int x)\n{\n    return %s;\n}\n")

    def compile(self, expr, tail=""):
        reducer = fu.Reducer()
        with tempfile.TemporaryDirectory(prefix="score_fn_") as tmp:
            src, out, full = (Path(tmp) / n for n in ("u.c", "reduced.o", "candidate.o"))
            text = self.UNIT % expr + tail
            src.write_text(text)
            key = score_fn.reduced_compile(reducer, text, "target", src, out, [])
            err = score_fn.compile_source(src, full, "prodg", [])
            hashes = [score_fn.codegen_hash(p, "target") if p.is_file() else None for p in (out, full)]
        return reducer, key, err, hashes

    def test_same_code_as_the_full_unit(self):
        for tail in ("", "int b(void)\n{\n    return target(K);\n}\n"):
            _reducer, key, err, (small, full) = self.compile("a(x) + K", tail)
            self.assertFalse(err)
            self.assertTrue(key)
            self.assertIsNotNone(small)
            self.assertEqual(small, full)

    def test_undefined_macro_and_error_text(self):
        reducer, key, err, _hashes = self.compile("GONE")
        self.assertIsNone(key)
        self.assertTrue(score_fn.same_errors(score_fn.known_error(reducer), err), (reducer.error, err))

    def test_line_macro_needs_the_full_unit(self):
        self.assertIsNone(self.compile("__LINE__")[1])


if __name__ == "__main__":
    unittest.main()
