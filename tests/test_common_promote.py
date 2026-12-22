import unittest

from tools.common_promote import (
    align_gap,
    insert_common_split,
    insert_configure_object,
    render_unit,
)


class CommonPromoteTests(unittest.TestCase):
    def test_align_gap_powers_of_two(self):
        self.assertEqual(align_gap(0x803E82B5, 0x803E82B6), 2)
        self.assertEqual(align_gap(0x803E03AA, 0x803E03AC), 4)
        self.assertEqual(align_gap(0x803E03A4, 0x803E03A8), 8)
        # Unexplained odd-address gap cannot be reached by alignment
        self.assertIsNone(align_gap(0x803E029E, 0x803E029F))
        self.assertIsNone(align_gap(0x803E02A0, 0x803E02A1))

    def test_render_unit_handles_scalars_packed_and_natural_gap(self):
        syms = {
            "lbl_803E03A8": (0x803E03A8, 1),
            "lbl_803E03A9": (0x803E03A9, 1),
            "lbl_803E03AC": (0x803E03AC, 21),
            "lbl_803E03C1": (0x803E03C1, 80),
            "lbl_803E0411": (0x803E0411, 71),
            "lbl_803E0458": (0x803E0458, 8),
            "lbl_803E0460": (0x803E0460, 16),
        }
        src, count = render_unit(0x803E03A8, 0x803E0470, syms)
        self.assertEqual(count, 7)
        self.assertIn('u8 lbl_803E03A8 __attribute__((section(".bss")));', src)
        self.assertIn('u8 lbl_803E03A9 __attribute__((section(".bss")));', src)
        self.assertIn(
            'struct __attribute__((packed)) { u8 b[0x15]; } lbl_803E03AC '
            '__attribute__((section(".bss"), aligned(4)));',
            src,
        )
        self.assertIn('u8 lbl_803E0458[0x8] __attribute__((section(".bss")));', src)

    def test_render_unit_uses_header_type_for_menu_stack(self):
        syms = {
            "lbl_803D9068": (0x803D9068, 4),
            "gMenuStack": (0x803D906C, 0x8C0),
            "lbl_803D992C": (0x803D992C, 4),
        }
        src, count = render_unit(0x803D9068, 0x803D9930, syms)
        self.assertEqual(count, 3)
        self.assertIn('#include "game/gamemenu.h"', src)
        self.assertIn('MenuFrame gMenuStack[10] __attribute__((section(".bss")));', src)
        # Header must follow earlier symbols so its extern does not reorder ProDG emission.
        self.assertLess(src.index("lbl_803D9068"), src.index('#include "game/gamemenu.h"'))
        self.assertLess(src.index('#include "game/gamemenu.h"'), src.index("MenuFrame gMenuStack[10]"))

    def test_render_unit_refuses_unexplained_interior_gap(self):
        syms = {
            "lbl_803E0298": (0x803E0298, 1),
            "lbl_803E0299": (0x803E0299, 1),
            "lbl_803E029A": (0x803E029A, 1),
            "lbl_803E029B": (0x803E029B, 1),
            "lbl_803E029C": (0x803E029C, 1),
            "lbl_803E029D": (0x803E029D, 1),
            "lbl_803E029F": (0x803E029F, 1),
        }
        with self.assertRaisesRegex(ValueError, "unexplained 1 B gap"):
            render_unit(0x803E0298, 0x803E02A0, syms)

    def test_render_unit_tiles_game_state_head(self):
        # Retail accesses every byte: word copies at +0x4/+0x8/+0xC, byte stores
        # at +0x6/+0x7, and sign-extended loads at +0xA/+0xB.
        syms = {
            "lbl_803E0298": (0x803E0298, 1),
            "gDifficulty": (0x803E0299, 1),
            "gSuperkitTotal": (0x803E029A, 1),
            "lbl_803E029B": (0x803E029B, 1),
            "lbl_803E029C": (0x803E029C, 1),
            "lbl_803E029D": (0x803E029D, 1),
            "lbl_803E029E": (0x803E029E, 1),
            "lbl_803E029F": (0x803E029F, 1),
            "lbl_803E02A0": (0x803E02A0, 1),
            "lbl_803E02A1": (0x803E02A1, 1),
            "lbl_803E02A2": (0x803E02A2, 1),
            "lbl_803E02A3": (0x803E02A3, 1),
            "lbl_803E02A4": (0x803E02A4, 1),
            "lbl_803E02A5": (0x803E02A5, 3),
        }
        src, count = render_unit(0x803E0298, 0x803E02A8, syms)
        self.assertEqual(count, 14)
        self.assertIn('u8 lbl_803E029E __attribute__((section(".bss")));', src)
        self.assertIn('u8 lbl_803E02A2 __attribute__((section(".bss")));', src)
        self.assertIn(
            'struct __attribute__((packed)) { u8 b[0x3]; } lbl_803E02A5 '
            '__attribute__((section(".bss")));',
            src,
        )

    def test_insert_common_split_orders_by_address_and_rejects_overlap(self):
        base = (
            "common/lbl_803124D0.c:\n"
            "\t.bss        start:0x803124D0 end:0x803127F0\n\n"
            "common/lbl_80312950.c:\n"
            "\t.bss        start:0x80312950 end:0x80312D50\n\n"
        )
        out = insert_common_split(base, "common/nucore_common.c", 0x8030FE80, 0x803124D0)
        self.assertTrue(out.startswith("common/nucore_common.c:\n"))
        out2 = insert_common_split(out, "common/lbl_803127F0.c", 0x803127F0, 0x80312950)
        self.assertLess(out2.index("common/lbl_803124D0.c:"), out2.index("common/lbl_803127F0.c:"))
        self.assertLess(out2.index("common/lbl_803127F0.c:"), out2.index("common/lbl_80312950.c:"))
        with self.assertRaisesRegex(ValueError, "overlaps"):
            insert_common_split(out2, "common/bad.c", 0x80312700, 0x80312800)

    def test_insert_configure_object(self):
        base = (
            '            Object(Matching, "common/lbl_804017F8.c", compiler="prodg", compiler_version=PRODG_VERSION, cflags=cflags_prodg),\n'
            '            Object(Matching, "nucore/ngc/nuerror_ngc.c", compiler="prodg", compiler_version=PRODG_VERSION, cflags=cflags_prodg),\n'
        )
        out = insert_configure_object(base, "common/podrace_common.c")
        self.assertIn('Object(Matching, "common/podrace_common.c"', out)
        self.assertLess(out.index("common/podrace_common.c"), out.index("nucore/ngc/nuerror_ngc.c"))


if __name__ == "__main__":
    unittest.main()
