import struct
import tempfile
import unittest
from pathlib import Path

from tests.test_strip_unused import make_elf
from tools.prodg_rodata_syms import POOL_END_NAME, add_rodata_end_symbol
from tools.strip_unused import Elf, SHT_RELA, SHT_SYMTAB, STB_LOCAL, STT_OBJECT


class ProdgRodataSymsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "obj.o"

    def symbols(self, elf):
        symtab = next(i for i, sh in enumerate(elf.sections) if sh[1] == SHT_SYMTAB)
        strs = elf.contents[elf.sections[symtab][6]]
        out = []
        for o in range(0, len(elf.contents[symtab]), 16):
            name, value, size, info, other, shndx = struct.unpack_from(">IIIBBH", elf.contents[symtab], o)
            nm = strs[name:strs.index(b"\x00", name)].decode()
            out.append((nm, value, size, info & 15, info >> 4, shndx))
        return out, elf.sections[symtab][7]

    def relocations(self, elf, name=".rela.text"):
        body = elf.contents[elf.index(name)]
        return [struct.unpack(">IIi", body[o:o + 12]) for o in range(0, len(body), 12)]

    def test_adds_end_marker_for_uncovered_rodata_and_shifts_global_relocs(self):
        # Section 1=.text, 2=.rodata (from make_elf with data_name=".rodata")
        symbols = [("fn", 0, 4, 2, 1), ("ext", 0, 0, 0, 0)]
        make_elf(self.path, symbols, text=b"\x4e\x80\x00\x20", data=b"\x3f\x80\x00\x00",
                 data_name=".rodata", relocations=[(0, 2, 0)])
        elf = Elf(self.path.read_bytes())
        before_syms, before_info = self.symbols(elf)
        ext_idx_before = next(i for i, s in enumerate(before_syms) if s[0] == "ext")
        self.assertEqual(add_rodata_end_symbol(elf), 1)
        after_syms, after_info = self.symbols(elf)
        self.assertEqual(after_info, before_info + 1)
        marker = after_syms[before_info]
        self.assertEqual(marker[:5], (POOL_END_NAME, 3, 1, STT_OBJECT, STB_LOCAL))
        self.assertEqual(marker[5], elf.index(".rodata"))
        # Global symbol relocations shifted by +1
        ext_idx_after = next(i for i, s in enumerate(after_syms) if s[0] == "ext")
        self.assertEqual(ext_idx_after, ext_idx_before + 1)
        self.assertEqual(self.relocations(elf), [(0, ext_idx_after << 8 | 1, 0)])
        # Idempotent
        self.assertEqual(add_rodata_end_symbol(elf), 0)

    def test_skips_when_rodata_already_covered_by_symbol(self):
        symbols = [("fn", 0, 4, 2, 1), ("pool", 0, 4, STT_OBJECT, 2, STB_LOCAL)]
        make_elf(self.path, symbols, text=b"\x4e\x80\x00\x20", data=b"\x3f\x80\x00\x00",
                 data_name=".rodata")
        elf = Elf(self.path.read_bytes())
        self.assertEqual(add_rodata_end_symbol(elf), 0)

    def test_skips_when_rodata_is_empty(self):
        symbols = [("fn", 0, 4, 2, 1)]
        make_elf(self.path, symbols, text=b"\x4e\x80\x00\x20")
        elf = Elf(self.path.read_bytes())
        self.assertEqual(add_rodata_end_symbol(elf), 0)


if __name__ == "__main__":
    unittest.main()
