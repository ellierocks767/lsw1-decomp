#!/usr/bin/env python3
"""Rescore historical function bodies in today's unit and test small codegen hypotheses."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from m2c_helpers import split_args
import class_rules
import order_search
import score_fn
import shared_work
from variant_search import VariantError, find_function

ROOT = Path(__file__).resolve().parents[1]


def insertion(head, source, text):
    """Retain helper declarations when the snapshot is a single pure insertion."""
    if not re.fullmatch(r'[a-f0-9]{40}', head or ''):
        return None
    base = subprocess.run(['git', 'show', f'{head}:{source}'], cwd=ROOT,
                          capture_output=True, text=True)
    if base.returncode:
        return None
    old, new = base.stdout.splitlines(True), text.splitlines(True)
    length = len(new) - len(old)
    if length <= 0:
        return None
    start = next((i for i, line in enumerate(old) if line != new[i]), len(old))
    if old[start:] == new[start + length:]:
        return ''.join(new[start:start + length])


def snapshots(name, unit, limit):
    """Read only the selected ledger, best first. Never install historical units."""
    source = f"src/{unit}.c"
    identity = dict(function=name, unit=unit, compiled_symbol=None)
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
    rows = []
    for path in sorted((shared_work.ledger_dir() / key).glob('[0-9]*.json')):
        try:
            row = json.loads(path.read_text())
            body = row['sources'][source]['text']
            if row.get('score') and body:
                rows.append((row['score'], path, body, row.get('head')))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for _, path, body, head in sorted(rows)[:limit]:
        yield str(path), body, insertion(head, source, body)


def history(name, unit, limit):
    yield from snapshots(name, unit, limit)
    # Older ledgers predate the numbered retail units.
    original = re.sub(r'_\d+$', '', unit)
    if original != unit:
        yield from snapshots(name, original, limit)
    farm = shared_work.farm_dir() / name
    paths = [root / 'sweep' / name / 'sweep_draft.c'
             for root in (ROOT / 'work', shared_work.shared_work())]
    paths += [farm / 'base.c', farm / 'base.prev.c']

    def farm_rank(path):
        score = re.match(r'output-(\d+)-', path.parent.name)
        return (int(score[1]) if score else float('inf'), path.name, path.parent.name)

    paths += sorted(farm.glob('output-*/source.c'), key=farm_rank)[:limit]
    for path in paths:
        try:
            yield str(path), path.read_text(errors='replace'), None
        except OSError:
            continue


def shared_pointers(body):
    """Unify initialized pointer locals in disjoint blocks at their common ancestor."""
    decl = re.compile(r'^( *)(struct \w+|[A-Za-z_]\w*) +(\*\s*)(\w+) *= *(\w+)\(', re.M)
    scopes, stack, ends = {}, [], {}
    for token in re.finditer(r'[{}]|^ *(?=\w)', body, re.M):
        if token[0] == '{':
            stack.append(token.start())
        elif token[0] == '}':
            if not stack:
                return
            ends[stack.pop()] = token.start()
        else:
            scopes[token.start()] = tuple(stack)
    if stack:
        return
    for a, b in itertools.combinations(decl.finditer(body), 2):
        if a[2] != b[2] or a[5] != b[5]:
            continue
        left, right = scopes[a.start()], scopes[b.start()]
        if not left or not right or ends[left[-1]] >= b.start():
            continue
        common = [p for p, q in zip(left, right) if p == q]
        start = common[-1] + 1 if common else 0
        indent = re.match(r'\n( +)', body[start:])
        if not indent:
            continue
        name = b[4]
        if re.search(r'\b' + name + r'\b', body[start:a.start()] + body[ends[left[-1]]:b.start()]):
            continue
        first = body[a.start(4):ends[left[-1]]]
        if a[4] != name and re.search(r'\b' + name + r'\b', first):
            continue
        first = re.sub(r'(?<![.>])\b' + a[4] + r'\b', name, first)
        yield f'share {a[4]}/{name}', (
            body[:start] + '\n' + indent[1] + a[2] + ' *' + name + ';' +
            body[start:a.start()] + a[1] + first + body[ends[left[-1]]:b.start()] +
            b[1] + body[b.start(4):])


def packed_fields(text, name):
    """Express single-bit copies through a big-endian union view on a unique word."""
    fn = find_function(text, name)
    copy = re.compile(
        r'(?P<dst>\w+->(?P<union>\w+)\.)bits = \((?P=dst)bits & ~(?P<mask>\w+)\) '
        r'\| \((?P<src>\w+->(?P=union)\.)bits & (?P=mask)\);')
    fields = {}
    for m in copy.finditer(fn.body):
        mask = m['mask']
        values = re.findall(r'\b' + mask + r'\s*=\s*(0x[0-9a-fA-F]+)\b', fn.before)
        if len(values) != 1:
            continue
        value = int(values[0], 16)
        if value.bit_count() == 1 and value < 2**32:
            fields.setdefault(m['union'], {})[32 - value.bit_length()] = mask
    for union, bits in fields.items():
        decl = re.compile(r'^( +)u32 bits;\s*\} ' + union + ';', re.M)
        matches = list(decl.finditer(fn.before))
        if len(matches) != 1:
            continue
        pos = matches[0].start()
        indent = matches[0][1]
        lines = ['struct {']
        offset = 0
        for index, mask in sorted(bits.items()):
            if index > offset:
                lines.append(f'    u32 : {index - offset};')
            lines.append(f'    u32 flag_{mask.lower()} : 1;')
            offset = index + 1
        lines.append('} flags;')
        view = ''.join(indent + line + '\n' for line in lines)

        def replace(match):
            if match['union'] != union or match['mask'] not in bits.values():
                return match[0]
            member = 'flags.flag_' + match['mask'].lower()
            return match['dst'] + member + ' = ' + match['src'] + member + ';'

        yield 'packed ' + union, (fn.before[:pos] + view + fn.before[pos:] +
                                 fn.head + copy.sub(replace, fn.body) + fn.tail)


def direct_buffers(body):
    """Fold byte-pointer aliases of member arrays, preserving signed byte reads."""
    decl = re.compile(r'^ +([su]8) *\* *(\w+);\n', re.M)
    changed = body
    names = []
    for kind, name in decl.findall(body):
        token = r'(?<![.>])\b' + name + r'\b'
        assign = re.compile(r'^ +' + token + r' = (\(s8\s*\*\))?(\w+->\w+(?:\.\w+)*);\n', re.M)
        matches = list(assign.finditer(changed))
        if len(matches) != 1:
            continue
        match = matches[0]
        tail = changed[match.end():]
        uses = list(re.finditer(token, tail))
        if not uses or not all(tail[m.end():].startswith('[') for m in uses):
            continue
        if len(re.findall(token, changed[:match.start()])) != 1:
            continue
        # A signed alias of an unsigned array needs a cast on reads only.
        def direct(m):
            cast = '(s8)' if match[1] and not re.match(r'\s*=(?!=)', tail[m.end():]) else ''
            return cast + match[2] + m[1]

        result, count = re.subn(token + r'(\[[^\[\]\n]+\])', direct, tail)
        if count != len(uses):
            continue
        prefix = re.sub(r'^ +' + kind + r' *\* *' + name + r';\n', '', changed[:match.start()], flags=re.M)
        changed = prefix + result
        names.append(name)
    if names:
        yield 'index members ' + ', '.join(names), changed


def variants(text, name):
    fn = find_function(text, name)
    body = fn.body
    yield from packed_fields(text, name)
    for label, changed in itertools.chain(direct_buffers(body), shared_pointers(body)):
        yield label, fn.before + fn.head + changed + fn.tail
    # Keep the original read at the short-circuit point. Require both arms to
    # overwrite the temporary before its next use.
    flags = re.compile(r'!(\w+)(?=\)\s*\{\s*(\w+) = 1;\s*\} else \{\s*\2 = 0;)')
    if flags.search(body):
        yield 'reuse flag', fn.before + fn.head + flags.sub(r'(\2 = \1) == 0', body) + fn.tail
        increment = re.compile(r'(!\w+\)\s*\{\s*)(\w+) = 1;(?=\s*\} else \{\s*\2 = 0;)')
        changed = increment.sub(r'\1\2++;', body)
        yield 'reuse flag and increment', fn.before + fn.head + re.sub(
            r'!(\w+)(?=\)\s*\{\s*(\w+)\+\+;\s*\} else \{\s*\2 = 0;)',
            r'(\2 = \1) == 0', changed) + fn.tail
    for m in re.finditer(r'^( +)(?:struct )?\w+ \*(\w+) = (&?\w+(?:(?:->|\.)\w+)*);$', body, re.M):
        tail = body[m.end():]
        uses = list(re.finditer(r'\b' + m[2] + r'\b', tail))
        if uses and all(tail[u.end():].startswith('->') for u in uses):
            changed = re.sub(r'\b' + m[2] + r'->', '(' + m[3] + ')->', tail)
            yield 'inline ' + m[2], fn.before + fn.head + body[:m.start()] + changed + fn.tail


def abi_variants(text, callee):
    """Swap adjacent GPR/FPR arguments together at every simple call and prototype."""
    calls, args = [], []
    for match in re.finditer(r'\b' + re.escape(callee) + r'\s*\(', text):
        if calls and match.start() < calls[-1][1]:
            return
        try:
            row, end = split_args(text, match.end() - 1)
        except ValueError:
            return
        calls.append((match.end(), end - 1))
        args.append(row)
    if len(calls) < 2:
        return
    types = args[0]
    if any(len(row) != len(types) for row in args) or not all(
            re.fullmatch(r'[us](8|16|32)|int|f32|float', t) for t in types):
        return
    for i in range(len(types) - 1):
        if types[i].startswith('f') == types[i + 1].startswith('f'):
            continue
        result = text
        for (start, end), row in reversed(list(zip(calls, args))):
            swapped = row.copy()
            swapped[i:i+2] = reversed(row[i:i+2])
            result = result[:start] + ', '.join(swapped) + result[end:]
        yield f'{callee} swap {i}/{i+1}', result


RULE_MODES = ('baseline', 'class', 'both')
BEAM_DEPTH = 3
BEAM_WIDTH = 2


def replay(seeds, name, scorer, output, budget, callee=None, rules='baseline', diagnoser=None):
    """Score SEEDS, then expand the ranked candidates within BUDGET scored texts.

    RULES picks the expansion: `baseline` runs `variants` (and `abi_variants`) one level
    from each seed; `class` runs a class-driven beam (`class_rules`, depth BEAM_DEPTH, the
    BEAM_WIDTH best children per level that are no worse than their parent) using
    DIAGNOSER(text) -> Diagnosis;
    `both` runs the beam, then the baseline with what budget is left."""
    started = time.monotonic()
    seen, attempts, ranked = set(), [], []
    stats = {}
    output.mkdir(parents=True, exist_ok=True)

    seeds_of = {}

    def attempt(origin, transform, text, parent=None, rule=None, rule_class=None):
        digest = hashlib.sha256(text.encode()).hexdigest()
        if digest in seen or len(seen) >= budget:
            return False
        seen.add(digest)
        begin = time.monotonic()
        parent_hash = attempts[parent - 1]['sha256'] if parent else None
        seed_hash = seeds_of.get(parent_hash, parent_hash) if parent_hash else digest
        seeds_of[digest] = seed_hash
        context = {'LSW1_BENCH_TRANSFORM': transform, 'LSW1_BENCH_ORIGIN': origin,
                   'LSW1_BENCH_SEED': seed_hash[:16]}
        if parent_hash:
            context['LSW1_BENCH_PARENT'] = parent_hash[:16]
        if rule_class:
            context['LSW1_BENCH_RULE_CLASS'] = rule_class
        report = scorer(text, len(seen), context)
        record = dict(origin=origin, transform=transform, sha256=digest,
                      seconds=round(time.monotonic() - begin, 3), parent=parent)
        if rule:
            record.update(rule=rule, rule_class=rule_class)
        for key in ('score', 'verdict', 'exact_insns', 'target_insns', 'error'):
            if key in report:
                record[key] = report[key]
        attempts.append(record)
        if 'score' in record:
            ranked.append((record['score'], len(attempts), text))
        key = rule or ('seed' if transform == 'seed' else 'baseline: ' + transform.split(' ')[0])
        row = stats.setdefault(key, dict(attempts=0, compiler_calls=0, errors=0,
                                         improvements=0, wins=0, seconds=0.0))
        row['attempts'] += 1
        row['compiler_calls'] += 1
        row['seconds'] = round(row['seconds'] + record['seconds'], 3)
        if 'score' not in record:
            row['errors'] += 1
        elif parent and 'score' in attempts[parent - 1] and record['score'] < attempts[parent - 1]['score']:
            row['improvements'] += 1
        if record.get('verdict') == 'MATCH':
            row['wins'] += 1
        return record.get('verdict') == 'MATCH'

    def beam():
        """Class-driven expansion; True on a strict MATCH."""
        frontier = sorted(ranked)[:BEAM_WIDTH]
        for _depth in range(BEAM_DEPTH):
            children = []
            for score, idx, text in frontier:
                begin = time.monotonic()
                diag = diagnoser(text)
                row = stats.setdefault('diagnose', dict(attempts=0, compiler_calls=0, errors=0,
                                                       improvements=0, wins=0, seconds=0.0))
                row['attempts'] += 1
                row['compiler_calls'] += 0 if diag.cached else 1
                row['seconds'] = round(row['seconds'] + time.monotonic() - begin, 3)
                attempts[idx - 1]['diagnosis'] = diag.as_dict()
                if diag.exact is not None and diag.exact != attempts[idx - 1].get('exact_insns'):
                    continue  # the -gstabs compile does not describe this candidate
                for klass, rule, label, changed in class_rules.candidates(text, diag):
                    if len(seen) >= budget:
                        return False
                    before = len(attempts)
                    if attempt(attempts[idx - 1]['origin'], label, changed, idx, rule, klass):
                        return True
                    # Equal-score children stay eligible: a different instruction order at the
                    # same exact count can still be one rewrite from the match.
                    if len(attempts) > before and 'score' in attempts[-1] and attempts[-1]['score'] <= score:
                        children.append((attempts[-1]['score'], len(attempts), changed))
                for klass in diag.classes:
                    if klass not in class_rules.RULES_BY_CLASS:
                        stats.setdefault(f'no rule: {klass}', dict(attempts=0, compiler_calls=0, errors=0,
                                                                  improvements=0, wins=0, seconds=0.0))
            if not children:
                return False
            frontier = sorted(children)[:BEAM_WIDTH]
        return False

    def baseline():
        for _, idx, text in sorted(ranked):
            changes = variants(text, name)
            if callee:
                changes = itertools.chain(changes, abi_variants(text, callee))
            for label, changed in changes:
                if attempt(attempts[idx-1]['origin'], label, changed, idx):
                    return True
                if len(seen) >= budget:
                    return False
        return False

    for origin, text in seeds:
        if attempt(origin, 'seed', text) or len(seen) >= budget:
            break
    else:
        done = False
        if rules in ('class', 'both') and diagnoser is not None:
            done = beam()
        if not done and rules in ('baseline', 'both') and len(seen) < budget:
            baseline()
    best = None
    if ranked:
        _, best, text = min(ranked)
        (output / 'best.c').write_text(text)
    else:
        (output / 'best.c').unlink(missing_ok=True)
    result = dict(name=name, rules=rules, budget=budget,
                  seconds=round(time.monotonic()-started, 3),
                  attempts=attempts, best=best, rule_stats=stats)
    (output / 'report.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def ordered_insertion(current, name, body):
    """Place the entire draft before the next address to avoid unintended inlining."""
    if not re.fullmatch(r'fn_[0-9A-F]{8}', name):
        return
    names = set(re.findall(r'^\w[^;(){}\n]*\b(fn_[0-9A-F]{8})\(', current, re.M))
    for other in sorted(n for n in names if n > name):
        try:
            fn = find_function(current, other)
        except VariantError:
            continue
        pos = len(fn.before)
        return current[:pos] + body.strip() + '\n\n' + current[pos:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('name')
    parser.add_argument('unit')
    parser.add_argument('--seed', type=Path, action='append', help='full unit, replaces discovery')
    parser.add_argument('--callee', help='test mixed integer/float argument order')
    parser.add_argument('--limit', type=int, default=16)
    parser.add_argument('--rules', choices=RULE_MODES, default='baseline',
                        help='expansion: baseline variants, the class-driven beam, or both')
    parser.add_argument('--output', type=Path, help='report directory (default work/replay/NAME)')
    args = parser.parse_args()
    if not re.fullmatch(r'\w+', args.name) or args.limit < 1:
        parser.error('expected a symbol and a positive limit')
    if not re.fullmatch(r'[\w./-]+', args.unit) or '..' in args.unit or args.unit.startswith('/'):
        parser.error('expected a unit path relative to src')
    source = ROOT / 'src' / (args.unit + '.c')
    current = source.read_text()
    skipped = []

    def seeds():
        if args.seed:
            for path in args.seed:
                text = path.read_text()
                try:
                    find_function(text, args.name)
                except VariantError as error:
                    skipped.append((str(path), str(error)))
                    continue
                yield str(path), text
            return
        try:
            find_function(current, args.name)
        except VariantError:
            pass
        else:
            yield str(source), current
        for origin, text, added in history(args.name, args.unit, 4):
            try:
                fn = find_function(text, args.name)
                body = fn.head + fn.body + '}'
                if added and body in added:
                    body = added
                elif origin.endswith('/sweep_draft.c'):
                    body = text
                else:
                    # Farm sources and multi-edit ledgers may carry local data externs.
                    externs = [m[0] for m in re.finditer(
                        r'^extern [^;{}()\n]*\b(lbl_[0-9A-F]{8})\b[^;{}()\n]*;', fn.before, re.M)
                        if m[1] in body]
                    if externs:
                        body = '\n'.join(externs) + '\n' + body
                candidate = score_fn.splice_body(current, args.name, body)
                yield origin, candidate
                if candidate.startswith(current.rstrip()) and body.strip() in candidate:
                    ordered = ordered_insertion(current, args.name, body)
                    if ordered:
                        yield origin + ' (address order)', ordered
            except (VariantError, ValueError) as error:
                skipped.append((origin, str(error)))

    extra = ['--no-queue', *order_search.compiler_args(None, source)]
    output = args.output or ROOT / 'work' / 'replay' / args.name
    with tempfile.TemporaryDirectory() as tmp, order_search.search_workers(1) as workers:
        def score(text, index, context=None):
            return order_search.score_source(args.name, text, extra, Path(tmp), index,
                                             'replay_candidates', workers=workers, context=context)
        def diagnoser(text):
            return class_rules.diagnose(text, args.name, source)
        result = replay(seeds(), args.name, score, output, args.limit, args.callee,
                        args.rules, diagnoser)
    rows = result['attempts']
    print(args.name, len(rows), 'attempts', result['seconds'], 'seconds', skipped)
    if result['best']:
        best = rows[result['best'] - 1]
        print(best['verdict'], best['exact_insns'], '/', best['target_insns'], best['transform'], output)
    else:
        print('no scored candidate', output)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
