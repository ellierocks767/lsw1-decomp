import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import pc_jp_symbols  # noqa: E402
from pc_jp_symbols import Want  # noqa: E402
from string_xrefs import Symbol  # noqa: E402

SYMBOLS = [
    Symbol("FnStrings", ".text", 0x80001000, 0x100, "type:function size:0x100"),
    Symbol("FnCallee", ".text", 0x80001100, 0x40, "type:function size:0x40"),
    Symbol("FnWeak", ".text", 0x80001140, 0x40, "type:function size:0x40"),
    Symbol("FnUnpaired", ".text", 0x80001180, 0x80, "type:function size:0x80"),
    Symbol("gState", ".bss", 0x80300000, 0x20, "type:object size:0x20"),
    Symbol("gFlag", ".sbss", 0x80400000, 0x4, "type:object size:0x4"),
]


def write_tables(directory: Path) -> tuple[Path, Path]:
    out = directory / "pc_analysis"
    out.mkdir()
    (out / "gc_pc_anchors.tsv").write_text(
        "# generated\ngc_addr\tgc_function\tpc_function\tevidence\taudit\n"
        "0x80001000\tfn_old_name\t0x00401000\tstrings 2: hello\tpartial: 1 constants\n"
        "0x80001100\tFnCallee\t0x00401100\tcallee of FnStrings\tsupported: 2 constants\n"
        "0x80001140\tFnWeak\t0x00401200\tshape, layout gap\tweak: 0 constants\n"
        "0x80001180\tFnUnpaired\t0x00401300\tstrings split 1: x\t\n")
    (out / "pc_functions.tsv").write_text(
        "# generated\npc_addr\tsize\tcallers\tgc_function\tmethod\n"
        "0x00401000\t0x100\t1\tFnStrings\tstrings\n0x00401100\t0x30\t2\tFnCallee\tcallee\n")
    (out / "gc_pc_globals.tsv").write_text(
        "# generated\ngc_addr\tgc_label\tpc_addr\tpaired_users\n"
        "0x80300000\tgState\t0x00750000\t3\n0x80400000\tgFlag\t0x00760000\t2\n")
    confirmed = directory / "pc_jp_globals.tsv"
    confirmed.write_text("# c\ngc_addr\tgc_label\tpc_jp_addr\tmeaning\tevidence\n"
                         "0x80400000\tgFlag\t0x00760004\tpause gate\tread both\n")
    return out, confirmed


class BuildEntriesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        out, confirmed = write_tables(Path(self.tmp.name))
        self.entries = pc_jp_symbols.build_entries(SYMBOLS, out, confirmed)
        self.by_name = {e.name: e for e in self.entries}

    def tearDown(self):
        self.tmp.cleanup()

    def test_names_come_from_symbols_not_the_table(self):
        self.assertIn("FnStrings", self.by_name)
        self.assertNotIn("fn_old_name", self.by_name)

    def test_tiers(self):
        self.assertEqual(self.by_name["FnStrings"].tier, "strong")    # strings outranks a partial audit
        self.assertEqual(self.by_name["FnCallee"].tier, "strong")     # supported audit
        self.assertEqual(self.by_name["FnWeak"].tier, "unverified")
        self.assertEqual(self.by_name["gState"].tier, "partial")

    def test_ambiguous_votes_are_left_out(self):
        self.assertNotIn("FnUnpaired", self.by_name)

    def test_confirmed_global_overrides_co_use(self):
        flag = self.by_name["gFlag"]
        self.assertEqual((flag.pc_addr, flag.tier), (0x00760004, "confirmed"))

    def test_sizes(self):
        self.assertEqual(self.by_name["FnCallee"].pc_size, 0x30)
        self.assertEqual(self.by_name["FnWeak"].pc_size, 0)
        self.assertEqual(self.by_name["gState"].gc_size, 0x20)

    def test_export_rows(self):
        text = pc_jp_symbols.export_tsv(self.entries)
        self.assertIn("function\tFnCallee\t0x80001100\t0x40\t0x00401100\t0x30\tstrong\tcallee\t", text)


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        out, confirmed = write_tables(Path(self.tmp.name))
        self.entries = pc_jp_symbols.build_entries(SYMBOLS, out, confirmed)

    def tearDown(self):
        self.tmp.cleanup()

    def resolve(self, *addrs):
        wants = [Want(a, "", "") for a in addrs]
        return pc_jp_symbols.resolve(wants, SYMBOLS, self.entries)

    def test_statuses(self):
        got = [(r.status, r.symbol.name if r.symbol else None, r.offset)
               for r in self.resolve(0x80001100, 0x80001010, 0x80001190, 0x80300001, 0x80500000)]
        self.assertEqual(got, [("paired", "FnCallee", 0), ("inside", "FnStrings", 0x10),
                               ("unpaired", "FnUnpaired", 0x10), ("inside", "gState", 1),
                               ("no GC symbol", None, 0)])

    def test_coverage_marks_rows_below_the_minimum(self):
        report = pc_jp_symbols.coverage_report(self.resolve(0x80001140, 0x80001100), "strong")
        self.assertIn("0x80001140\tFnWeak\tbelow strong", report)
        self.assertIn("0x80001100\tFnCallee\tpaired\t0x00401100", report)

    def test_header_includes_only_paired_rows_at_the_minimum_tier(self):
        wants = [Want(0x80001100, "Callee", ""), Want(0x80001140, "", ""), Want(0x80001010, "", ""),
                 Want(0x80400000, "", ""), Want(0x80001000, "Callee", "")]
        resolved = pc_jp_symbols.resolve(wants, SYMBOLS, self.entries)
        text, missing = pc_jp_symbols.header_text(resolved, "strong", "ab" * 32, 0x400000,
                                                  [(".text", 0x401000, 0x1000)], "lsw1::pc")
        self.assertIn("inline constexpr std::uintptr_t Callee = 0x00401100;", text)
        self.assertIn("inline constexpr std::uint32_t CalleeSize = 0x30;", text)
        self.assertIn("inline constexpr std::uintptr_t gFlag = 0x00760004;", text)
        self.assertNotIn("gFlagSize", text)
        self.assertIn('{".text", 0x00401000, 0x00001000},', text)
        self.assertEqual(len(missing), 3)
        self.assertTrue(missing[0].startswith("0x80001140 (FnWeak): unverified"))
        self.assertIn("FnStrings+0x10", missing[1])
        self.assertIn("not a unique C++ identifier", missing[2])


class LoadWantsTest(unittest.TestCase):
    def test_comments_header_and_short_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "want.tsv"
            path.write_text("# c\ngc_addr\tname\tuse\n0x80001000\n0x80001100\tCallee\tframe hook\n")
            self.assertEqual(pc_jp_symbols.load_wants(path),
                             [Want(0x80001000, "", ""), Want(0x80001100, "Callee", "frame hook")])


class PeLayoutTest(unittest.TestCase):
    def test_virtual_sizes_include_bss(self):
        data = bytearray(0x400)
        struct.pack_into("<I", data, 0x3C, 0x80)
        data[0x80:0x84] = b"PE\0\0"
        struct.pack_into("<H", data, 0x86, 2)            # sections
        struct.pack_into("<H", data, 0x94, 0xE0)         # optional header size
        struct.pack_into("<I", data, 0x98 + 28, 0x400000)
        table = 0x98 + 0xE0
        for i, (name, vsize, rva, raw) in enumerate(((b".text", 0x1234, 0x1000, 0x1400),
                                                     (b".data", 0x9000, 0x3000, 0x200))):
            entry = table + 40 * i
            data[entry:entry + len(name)] = name
            struct.pack_into("<IIII", data, entry + 8, vsize, rva, raw, 0x400)
        self.assertEqual(pc_jp_symbols.pe_layout(bytes(data)),
                         (0x400000, [(".text", 0x401000, 0x1234), (".data", 0x403000, 0x9000)]))


if __name__ == "__main__":
    unittest.main()
