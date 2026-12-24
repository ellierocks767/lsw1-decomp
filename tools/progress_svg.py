#!/usr/bin/env python3
"""Draw the README's progress tables from an exported snapshot and symbols.txt."""

import argparse
import json
from pathlib import Path

MATCHED = 'Matched code (objdiff report, strict relocation comparison)'
NAMING = 'Symbol naming (config/GL5E4F/symbols.txt)'
COLUMNS = ((16, 'start'), (330, 'end'), (440, 'end'), (544, 'end'))
ROW = 28


def tables(symbols, measures):
    """Return (title, header, rows) for each table; missing or impossible counts raise."""
    matched_rows = []
    for label, key in [('Code bytes', 'code'), ('Functions', 'functions')]:
        matched, total = int(measures['matched_' + key]), int(measures['total_' + key])
        if not 0 <= matched <= total or total <= 0:
            raise ValueError(f'Invalid {key} counts in snapshot')
        matched_rows.append((label, f'{matched:,}', f'{total:,}', f'{matched / total * 100:.2f}%'))
    named_rows = []
    for section in ('text', 'rodata', 'bss'):
        stats = symbols['sections'][section]
        named, total = stats['named'], stats['total']
        label = '.text (functions)' if section == 'text' else '.' + section
        named_rows.append((label, f'{named:,}', f'{total:,}', f'{named / total * 100:.1f}%' if total else 'N/A'))
    return [(MATCHED, ('Measure', 'Matched', 'Total', 'Progress'), matched_rows),
            (NAMING, ('Section', 'Named', 'Total', 'Progress'), named_rows)]


def render(symbols, measures):
    body, y = [], 0

    def line(cells, style):
        for (x, anchor), cell in zip(COLUMNS, cells):
            body.append(f'<text x="{x}" y="{y + 19}" text-anchor="{anchor}" class="{style}">{cell}</text>')

    for title, header, rows in tables(symbols, measures):
        y += 6
        line((title,), 'head')
        y += ROW
        for cells, style in [(header, 'head'), *((row, 'cell') for row in rows)]:
            line(cells, style)
            y += ROW
            body.append(f'<path d="M0 {y}.5H560" class="rule"/>')
    height = y + 8
    # GitHub shows the image on a light or dark page, so the colours follow the viewer's theme.
    return '\n'.join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="560" height="{height}" viewBox="0 0 560 {height}" role="img">',
        '<title>Matching and symbol naming progress</title>',
        '<style>text{font:14px -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;fill:#1f2328}'
        '.head{font-weight:600}.rule{stroke:#d1d9e0}'
        '@media(prefers-color-scheme:dark){text{fill:#f0f6fc}.rule{stroke:#3d444d}}</style>',
        *body, '</svg>', ''])


def main():
    import progress

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path, help='output of tools/export_progress.py')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    symbols = progress.compute_symbol_stats(progress.read_symbols(progress.SYMBOLS_PATH))
    args.output.write_text(render(symbols, json.loads(args.snapshot.read_text())['latest']['measures']))


if __name__ == '__main__':
    main()
