"""Regression tests for stack arrays m2c indexes without declaring."""

import textwrap
import unittest

from tools import sweep  # noqa: F401
from sweep_repairs.undeclared_stack_arrays import buffer_reads, undeclared_stack_arrays

ASM = "\n".join(f"/* 80000000 00000000  00 00 00 00 */\t{i}" for i in (
    "stwu r1, -0x338(r1)", "mflr r0", "stmw r30, 0x330(r1)", "stw r0, 0x33c(r1)", "blr"))
BODY = textwrap.dedent("""\
    void f(s32 i) {
        s16 *p;

        p = &sp8;
        (&sp8)[i] = -1;
        *(s32 *)(i + &sp118) = 0;
        *(s32 *)(&sp118 + (i * 4)) = (&sp118)[2];
        g(&sp8);
    }
    """)


class UndeclaredStackArraysTests(unittest.TestCase):
    def test_sizes_arrays_from_the_next_slot_and_the_saved_registers(self):
        result = undeclared_stack_arrays(BODY, ASM)
        self.assertIn(f"    s16 sp8[{0x110 // 2}];\n", result)
        self.assertIn(f"    s32 sp118[{(0x330 - 0x118) // 4}];\n", result)
        self.assertIn("p = sp8;", result)
        self.assertIn("sp8[i] = -1;", result)
        self.assertIn("g(sp8);", result)

    def test_byte_offsets_are_not_scaled_by_the_element_type(self):
        result = undeclared_stack_arrays(BODY, ASM)
        self.assertIn("*(s32 *)(i + (s8 *) sp118) = 0;", result)
        self.assertIn("*(s32 *)((s8 *) sp118 + (i * 4)) = sp118[2];", result)

    def test_takes_the_element_type_of_an_array_cast(self):
        body = "void f(void) {\n    memset((s16 (*)[]) &sp8, 0, 0x40);\n    g((&sp8)[1], sp48);\n}\n"
        self.assertEqual(undeclared_stack_arrays(body, ASM),
                         "void f(void) {\n    s16 sp8[32];\n    memset(sp8, 0, 0x40);\n    g(sp8[1], sp48);\n}\n")

    def test_leaves_declared_slots_and_structs(self):
        for decl in ("s32 sp8;", "s32 sp8[4];", "struct nuvec_s sp8;"):
            body = f"void f(void) {{\n    {decl}\n    g(&sp8);\n}}\n"
            self.assertEqual(undeclared_stack_arrays(body, ASM), body)
        body = "void f(void) {\n    g(&sp8);\n    sp8.x = 0;\n}\n"
        self.assertEqual(undeclared_stack_arrays(body, ASM), body)

    def test_resolves_the_raw_stack_pointer_to_a_slot(self):
        body = ("void f(s32 i) {\n    void *temp_r1;\n    s32 sp8;\n\n    temp_r1 = sp - 0x338;\n"
                "    g((i << 6) + (sp - 0x338) + 0x48);\n    h((i * 4) + temp_r1 + 8);\n}\n")
        self.assertEqual(undeclared_stack_arrays(body, ASM),
                         f"void f(s32 i) {{\n    s32 sp48[{(0x330 - 0x48) // 4}];\n    void *temp_r1;\n    s32 sp8;\n\n"
                         "    g((i << 6) + (s8 *) sp48);\n    h((i * 4) + (s8 *) &sp8);\n}\n")

    def test_reads_values_out_of_a_declared_buffer(self):
        asm = ASM + "".join(f"\n/* 0 0 0 */\t{i}" for i in (
            "lhz r5, 0x4c(r1)", "lfs f1, 0x50(r1)", "lwz r3, 0x90(r1)"))
        body = "void f(void) {\n    char sp30[0x38];\n    g(sp30, sp4C, sp50, sp90);\n}\n"
        self.assertEqual(buffer_reads(body, asm),
                         "void f(void) {\n    char sp30[0x38];\n    g(sp30, (*(u16 *) (sp30 + 0x1C)), "
                         "(*(f32 *) (sp30 + 0x20)), sp90);\n}\n")

    def test_needs_a_target_frame(self):
        self.assertEqual(undeclared_stack_arrays(BODY, "blr"), BODY)


if __name__ == "__main__":
    unittest.main()
