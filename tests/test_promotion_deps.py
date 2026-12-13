import unittest
from unittest import mock

from tools import promotion_deps as deps


class PromotionTests(unittest.TestCase):
    def test_split_inventory_counts_strict_and_whole_sections_once(self):
        unit = dict(name="main/test", measures=dict(matched_code="40", matched_data="8"),
                    functions=[dict(name="done", size="40", fuzzy_match_percent=100),
                               dict(name="missing", size="16"),
                               dict(name="draft", size="20", fuzzy_match_percent=25),
                               dict(name="literal", size="64", fuzzy_match_percent=98)],
                    sections=[dict(name=".text", size="140", fuzzy_match_percent=80),
                              dict(name=".data", size="8", fuzzy_match_percent=100),
                              dict(name=".rodata", size="32", fuzzy_match_percent=99),
                              dict(name=".bss", size="12")])
        scores = {"missing": deps.target_scores.Score(16, "test"),
                  "draft": deps.target_scores.Score(20, "test", .75, "ledger")}
        row = deps.dependencies(unit, scores, {"literal": ".rodata reloc"}, {"literal", "draft"})
        self.assertEqual(row["unit"], "test")
        self.assertEqual(row["remaining_bytes"], 144)
        self.assertEqual(row["matched_bytes"], 48)
        self.assertEqual([f["state"] for f in row["functions"]], ["missing", "unmatched"])
        self.assertEqual(row["functions"][1]["ratio"], .75)
        self.assertEqual(row["strict_only"][0]["note"], ".rodata reloc")
        self.assertEqual([s["section"] for s in row["data"]], [".rodata", ".bss"])

    def test_fewest_remaining_then_most_done_then_linked(self):
        rows = [dict(unit=u, remaining_bytes=left, matched_bytes=done, linked=linked)
                for u, left, done, linked in (("a", 80, 400, False), ("b", 40, 10, False),
                                               ("c", 40, 80, False), ("d", 0, 128, True))]
        self.assertEqual([r["unit"] for r in deps.ranking(rows)], list("cbad"))

    def test_zero_bytes_still_needs_relocation_and_linked_range_proof(self):
        build = object.__new__(deps.Build)
        build.splits = "test.c:\n  .text start:0x1000 end:0x1010\n"
        build.built = build.retail = mock.Mock(data=b"")
        build.diffs = [0x1004, 0x1010]
        build.symbols = build.dol = build.linked = None
        with mock.patch.object(deps.vf, "Elf"), mock.patch.object(deps.Path, "is_file", return_value=True), \
             mock.patch.object(deps.verify_unit, "prove_unit", return_value=None), \
             mock.patch.object(deps.verify_unit, "LAST_REFUSAL", ".text: relocations differ"), \
             mock.patch.object(deps.verify_unit, "check_linked_bss", return_value="wrong .bss address"):
            row = build.inspect(dict(name="test", metadata=dict(complete=True)), {}, {})
        self.assertEqual(row["remaining_bytes"], 0)
        self.assertEqual(row["blockers"], ["1 linked bytes differ, first at 0x00001004",
                                          ".text: relocations differ", "wrong .bss address"])
