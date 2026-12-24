import unittest
from xml.etree import ElementTree

from tools.progress_svg import render


class ProgressSvgTests(unittest.TestCase):
    SYMBOLS = {'sections': {s: {'named': 1, 'total': 4} for s in ('text', 'rodata', 'bss')}}

    def test_draws_counts_and_keeps_naming_separate(self):
        svg = render(self.SYMBOLS, {'matched_code': 1920, 'total_code': 1569532,
                                    'matched_functions': 22, 'total_functions': 4147})
        text = [node.text for node in ElementTree.fromstring(svg).iter('{http://www.w3.org/2000/svg}text')]
        code = text.index('Code bytes')
        self.assertEqual(text[code:code + 4], ['Code bytes', '1,920', '1,569,532', '0.12%'])
        naming = text.index('.text (functions)')
        self.assertEqual(text[naming:naming + 4], ['.text (functions)', '1', '4', '25.0%'])

    def test_missing_or_invalid_evidence_fails(self):
        for measures in ({}, {'matched_code': 2, 'total_code': 1}, {'matched_code': 0, 'total_code': 0}):
            with self.assertRaises((KeyError, ValueError)):
                render(self.SYMBOLS, measures)


if __name__ == '__main__':
    unittest.main()
