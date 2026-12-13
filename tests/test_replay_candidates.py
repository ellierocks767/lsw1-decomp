import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import replay_candidates as replay


class ReplayTests(unittest.TestCase):
    def test_restore_only_pure_insertions(self):
        with patch.object(replay.subprocess, 'run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = 'a\nb\n'
            self.assertEqual(replay.insertion('a'*40, 'src/f.c', 'a\nc\nb\n'), 'c\n')
            self.assertIsNone(replay.insertion('a'*40, 'src/f.c', 'a\nc\nd\n'))

    def test_order_skips_prototype(self):
        source = 'void fn_80000002();\nvoid fn_80000003() {}\n'
        out = replay.ordered_insertion(source, 'fn_80000001', 'void fn_80000001() {}')
        self.assertEqual(out.splitlines()[1], 'void fn_80000001() {}')

    def test_share_preserves_surrounding_source(self):
        source = """int x;
void f() {
    if (x) {
        struct s *a = alloc(sizeof(*a));
        a->a = 1;
    }
    if (x) {
        struct s *b = alloc(sizeof(*b));
    }
}
int y;
"""
        [(label, result)] = replay.variants(source, 'f')
        self.assertTrue(result.startswith('int x;\nvoid f() {\n    struct s *b;'))
        self.assertEqual(result.count('b = alloc(sizeof(*b));'), 2)
        self.assertIn('b->a = 1;', result)
        self.assertTrue(result.endswith('int y;\n'))
        self.assertFalse(list(replay.variants(source.replace('*b = alloc', '*b = other'), 'f')))

    def test_packed_big_endian(self):
        source = """enum { A = 0x8000, B = 0x4000 };
struct s {
    union {
        u32 bits;
    } mode;
};
void f() {
    d->mode.bits = (d->mode.bits & ~A) | (s->mode.bits & A);
    d->mode.bits = (d->mode.bits & ~B) | (s->mode.bits & B);
}
"""
        [(_, result)] = replay.packed_fields(source, 'f')
        self.assertIn('u32 : 16;', result)
        self.assertIn('d->mode.flags.flag_a = s->mode.flags.flag_a;', result)
        self.assertIn('u32 flag_b : 1;', result)

    def test_abi_all_calls(self):
        src = 'void g(s32, f32);\nvoid f() { g(i, h(a,b)); g(1, x); }'
        [(_, out)] = replay.abi_variants(src, 'g')
        self.assertEqual(out, 'void g(f32, s32);\nvoid f() { g(h(a,b), i); g(x, 1); }')
        self.assertFalse(list(replay.abi_variants(src + 'g(x);', 'g')))

    def test_budget_dedup_and_provenance(self):
        source = 'void f() { if (!flag) { x = 1; } else { x = 0; } }'
        seeds = [('bad', 'bad'), ('farm', source), ('duplicate', source)]

        contexts = []

        def score(text, index, context):
            contexts.append(context)
            if text == 'bad':
                return dict(verdict='ERROR', error='missing declaration')
            if text == source:
                return dict(verdict='MISMATCH', score=[1])
            return dict(verdict='MATCH', score=[0])

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            report = replay.replay(seeds, 'f', score, path, 4)
            self.assertEqual(report['best'], 3)
            self.assertEqual(report['attempts'][2]['parent'], 2)
            # Lineage reaches the bench event: the derived candidate names its parent and seed.
            parent = report['attempts'][1]['sha256'][:16]
            self.assertEqual(contexts[2]['LSW1_BENCH_PARENT'], parent)
            self.assertEqual(contexts[2]['LSW1_BENCH_SEED'], parent)
            self.assertEqual(contexts[2]['LSW1_BENCH_TRANSFORM'], report['attempts'][2]['transform'])
            self.assertNotIn('LSW1_BENCH_PARENT', contexts[0])
            self.assertIn('(x = flag) == 0', (path / 'best.c').read_text())
            self.assertEqual(json.loads((path / 'report.json').read_text()), report)
            self.assertIsNone(replay.replay(seeds, 'f', score, path, 1)['best'])
            self.assertFalse((path / 'best.c').exists())

    def test_direct_buffers_preserve_signed_load_and_writable_store(self):
        body = """
    s8* line;
    s8 *word;
    line = (s8*)p->line.b;
    word = (s8*)p->word.b;
    word[i] = line[j];
"""
        [(_, out)] = replay.direct_buffers(body)
        self.assertEqual(out.strip(), 'p->word.b[i] = (s8)p->line.b[j];')
        self.assertFalse(list(replay.direct_buffers(body + '    escape(line, word);\n')))

    def test_numbered_unit_also_reads_original_ledger(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(replay.shared_work, 'shared_work', return_value=Path(tmp)), \
                patch.object(replay, 'snapshots', return_value=[]) as snapshots:
            list(replay.history('f', 'auto/game/levels_3', 4))
            self.assertEqual([call.args[1] for call in snapshots.call_args_list],
                             ['auto/game/levels_3', 'auto/game/levels'])
