"""Exercise mismatch diagnosis through the verifier's actual alignment."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import mismatch_classify as mc
from tools import score_fn
from tools import verify_fn as vf

ROOT = Path(__file__).resolve().parents[1]
BLR, BL, NOP = 0x4e800020, 0x48000001, 0x60000000
LI, LI4, LWZ, STW = 0x38600001, 0x38800001, 0x80640008, 0x90640008
MR, FMR = 0x7c832378, 0xfc201090
ADD, ADD_SWAP = 0x7c642a14, 0x7c652214
CMP, CMP_SWAP = 0x7c042800, 0x7c052000
BEQ, BNE, BLT, BGT = 0x41820008, 0x40820008, 0x41800008, 0x41810008


def func(words):
    insns = [vf.Insn(w, 0, None) if isinstance(w, int) else w for w in words]
    return vf.Func("test", None, None, 0, len(words) * 4, insns)


def diagnose(left, right):
    t, m = func(left), func(right)
    report = vf.compare_functions(t, m, vf.SymbolTable(text=""), None)
    return mc.classify_functions(report, t, m)


class DecoderTests(unittest.TestCase):
    def test_operands(self):
        for word, text in [
            (MR, "mr r3, r4"), (MR | 1, "mr. r3, r4"), (FMR, "fmr f1, f2"),
            (LI, "li r3, 1"), (0x3c60ffff, "lis r3, -1"), (NOP, "nop"), (BLR, "blr"),
            (0x9421fff0, "stwu r1, -16(r1)"), (0x7c0802a6, "mflr r0"),
            (0x7c0803a6, "mtlr r0"), (0x7c6903a6, "mtctr r3"),
            (CMP, "cmpw r4, r5"), (CMP | 64, "cmplw r4, r5"),
            (0x2c03ffff, "cmpwi r3, -1"), (0x2803ffff, "cmplwi r3, 65535"),
            (0x5464063e, "clrlwi r4, r3, 24"), (0x5464103a, "slwi r4, r3, 2"),
            (0x5464f0be, "srwi r4, r3, 2"), (0x7c641670, "srawi r4, r3, 2"),
            (0x7c640774, "extsb r4, r3"), (0x7c640734, "extsh r4, r3"),
            (0x7c64282e, "lwzx r3, r4, r5"), (0xec22182a, "fadds f1, f2, f3"),
            (0xec2220fa, "fmadds f1, f2, f3, f4"), (0x4cc63182, "crclr crb6"),
            (0, ".word 0x00000000"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(str(mc.decode(word)), text)

    def test_branch_fields_and_targets(self):
        for word, name in [(BEQ, "beq"), (BNE, "bne"), (BLT, "blt"), (0x40800008, "bge")]:
            self.assertEqual(mc.decode(word).mnemonic, name)
        x = mc.decode(0x4182fffc, pc=16)
        self.assertEqual((x.bo, x.bi, x.target, x.rc), (12, 2, 12, False))
        self.assertEqual(mc.decode(0x4bfffff9, pc=16).target, 8)
        self.assertEqual(mc.decode(0x48000012, pc=64).target, 16)


class ClassificationTests(unittest.TestCase):
    def check(self, expected, left, right):
        result = diagnose(left, right)
        self.assertEqual(result["class"], expected, mc.format_text(result))
        self.assertEqual(result["abstain"], expected == "semantic-unknown")
        self.assertTrue(result["reason"])
        self.assertEqual(result["first_divergence"], result["windows"][0]["evidence"][0])
        self.assertIn(expected, mc.format_text(result))
        self.assertIn(result["confidence"], ("high", "medium", "low"))
        return result

    def reject(self, label, left, right):
        result = diagnose(left, right)
        self.assertNotEqual(result["class"], label, mc.format_text(result))

    def test_scheduling(self):
        middle = [LWZ, STW, ADD, CMP, NOP, FMR, MR, LI4]
        r = self.check("scheduling", [LI, *middle], [*middle, LI])
        self.assertEqual(r["summary"], {"scheduling": 1})
        self.assertEqual(r["windows"][0]["end_t"], 9)
        self.assertIsNone(r["first_divergence"]["index_m"])
        self.reject("scheduling", [LI, LWZ], [LWZ, LI + 1])

    def test_register(self):
        r = self.check("register", [LI, NOP, STW], [LI4, NOP, STW + 4])
        self.assertEqual(r["summary"], {"register": 1, "constant": 1})
        self.assertEqual(r["windows"][0]["alignment"], [("equal", 0, 1, 0, 1)])
        self.assertEqual(len(r["windows"][0]["context"]), 3)
        self.reject("register", [LI], [LI4, MR])
        self.reject("register", [ADD], [ADD | 1])

    def test_copy(self):
        self.check("copy", [LI], [LI4, MR])
        self.check("copy", [FMR, LWZ], [LWZ])
        self.reject("copy", [MR], [MR | 1])
        self.reject("copy", [LI], [LI4 + 3, MR])

    def test_width_and_signedness(self):
        for x, y in [(LWZ, 0x88640008), (0xa0640008, 0xa8640008),
                     (CMP, CMP | 64), (0x2c030000, 0x28030000),
                     (0x5464f0be, 0x7c641670), (0x7c640774, 0x5464063e)]:
            self.check("width-signedness", [x], [y])
        self.check("width-signedness", [ADD, 0x7c640734], [ADD])
        self.reject("width-signedness", [LWZ], [STW])
        self.reject("width-signedness", [LWZ], [0x88640010])

    def test_operand_order(self):
        self.check("operand-order", [ADD], [ADD_SWAP])
        self.check("operand-order", [CMP, BLT], [CMP_SWAP, BGT])
        self.reject("operand-order", [CMP, BLT], [CMP_SWAP, BLT])
        self.reject("operand-order", [0x7c642850], [0x7c652050])  # subf

    def test_two_instruction_deletion_is_not_a_compare_pair(self):
        self.check("copy", [MR, FMR, BLR], [BLR])
        self.check("semantic-unknown", [CMP, BLT], [CMP_SWAP])

    def test_branch_shape(self):
        self.check("branch-shape", [BEQ], [BNE])
        self.check("branch-shape", [BEQ], [BEQ + 4])
        self.check("branch-shape", [NOP], [NOP, 0x48000008])
        self.check("branch-shape", [BEQ], [BNE, 0x48000008])
        self.reject("branch-shape", [NOP], [NOP, BL])

    def test_constant(self):
        self.check("constant", [LI], [LI + 1])
        self.reject("constant", [LI], [LI4])
        self.reject("constant", [BEQ], [BEQ + 4])

    def test_stack(self):
        self.check("stack", [0x9421fff0], [0x9421ffe0])
        self.check("stack", [0x80610008], [0x80610010])
        self.reject("stack", [LWZ], [LWZ + 8])

    def test_abi(self):
        self.check("abi", [LI, BL], [LI4, BL])
        self.check("abi", [FMR, BL], [0xfc601090, BL])
        self.check("abi", [LI, BLR], [LI4, BLR])
        self.check("abi", [BL, STW], [BL, STW | 0x00800000])
        self.reject("abi", [STW, BL], [STW | 0x00800000, BL])
        self.reject("abi", [LI, BEQ, BL], [LI4, BEQ, BL])
        self.reject("abi", [BL, 0x7d832214], [BL, 0x7da32214])

    def test_reloc(self):
        def call(addend, name="foo", word=BL):
            return vf.Insn(word, 0x03fffffc, vf.Ref(10, name, addend, False, None))
        r = self.check("reloc", [call(0)], [call(4)])
        self.assertIn("foo+0x4", r["first_divergence"]["mine"])
        self.reject("reloc", [call(0)], [call(0, word=BL + 16)])
        self.reject("reloc", [call(0)], [call(0, word=BL - 1)])
        self.assertTrue(diagnose([call(0)], [call(0, "bar")])["abstain"])

    def test_mapped_references_are_checked_individually(self):
        def call(name):
            return vf.Insn(BL, 0x03fffffc, vf.Ref(10, name, 0, False, None))
        t, m = func([call("a"), call("b")]), func([call("c"), call("d")])
        report = vf.Report("test", rows=[(0, 0, "mapped", ""), (1, 1, "mapped", "")],
                           mappings=[("c -> a", "verified: same address"),
                                     ("d -> b", "unverified: by consistency")])
        r = mc.classify_functions(report, t, m)
        self.assertEqual(r["first_divergence"]["index_m"], 1)
        self.assertTrue(r["abstain"])

    def test_unknown_and_ambiguous(self):
        self.check("semantic-unknown", [0], [1])
        self.check("semantic-unknown", [LWZ], [STW])
        r = self.check("semantic-unknown", [ADD, LI], [ADD_SWAP, LI + 1])
        self.assertIn("constant", r["reason"])
        self.assertIn("operand-order", r["reason"])
        r = self.check("semantic-unknown", [LI, LI4], [LI4, LI])
        self.assertIn("scheduling", r["reason"])
        self.assertIn("register", r["reason"])
        self.reject("semantic-unknown", [LI], [LI4])

    def test_no_difference_or_data_only(self):
        r = diagnose([LI], [LI])
        self.assertIsNone(r["first_divergence"])
        self.assertEqual(r["windows"], [])
        self.assertTrue(r["abstain"])
        report = vf.Report("test", rows=[(0, 0, "ok", "")],
                           diffs=[vf.Diff("data", None, None, "bytes differ")])
        r = mc.classify_functions(report, func([LI]), func([LI]))
        self.assertTrue(r["abstain"])
        self.assertIn("bytes differ", mc.format_text(r))


class RetailTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "build/GL5E4F/obj/numath/nurand.o").exists()
                         and (ROOT / "orig/GL5E4F/sys/main.dol").exists()
                         and not score_fn.missing_toolchain("prodg"), "requires retail build")
    def test_changed_rng_constant(self):
        # Perturb a promoted function so improving a candidate won't break this test.
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "body.c"
            body.write_text("u32 NuRandInt(void) {\n"
                            "    fseed = fseed * 0x19660d + 0x3c6ef35e;\n"
                            "    return fseed;\n}\n")
            out = subprocess.check_output(
                [sys.executable, "tools/mismatch_classify.py", "NuRandInt",
                 "src/numath/nurand.c", "--body", body, "--json"], cwd=ROOT, text=True)
        result = json.loads(out)
        self.assertEqual(result["summary"], {"constant": 1})
        self.assertIn("addi", result["first_divergence"]["target"])


if __name__ == "__main__":
    unittest.main()
