# SPDX-License-Identifier: GPL-3.0-or-later
"""Native account validation is read-only and confined to its own account."""

import unittest
from unittest.mock import Mock

import smartcontract as sc
from smartcontract import addi, assemble, ecall, lw

ADDRESS = b"a" * 20
CALLER = b"b" * 20
PHASE = assemble(addi(10, 0, sc.SYS_AA_PHASE), ecall())
INVOKE = assemble(
    addi(10, 0, sc.SYS_CALL), addi(11, 0, 512), addi(12, 0, 0),
    addi(13, 0, 0), addi(14, 0, -1), addi(16, 0, 896), ecall(),
    lw(10, 16),
)


class TestNativeAAPhase(unittest.TestCase):
    def execute(self, code, phase, **kwargs):
        return sc.execute_contract(
            code, ADDRESS, CALLER, aa_phase=phase, native_balances=True,
            block_height=12, **kwargs,
        )

    def test_phase_and_nested_call_context(self):
        for phase in (0, sc.AA_VALIDATION, sc.AA_EXECUTION):
            result = self.execute(PHASE, phase)
            self.assertTrue(result.success)
            self.assertEqual(result.result, phase)
        nested = self.execute(INVOKE, sc.AA_EXECUTION, code_reader=lambda _: PHASE)
        self.assertTrue(nested.success)
        self.assertEqual(nested.result, 0)

    def test_validation_storage_reads_are_namespaced(self):
        code = assemble(addi(11, 0, 1), addi(10, 0, sc.SYS_SLOAD), ecall())
        reader = Mock(return_value=9)
        result = self.execute(code, sc.AA_VALIDATION, reader=reader)
        self.assertTrue(result.success)
        self.assertEqual(result.result, 9)
        reader.assert_called_once_with(sc.storage_key(ADDRESS, 1))
        self.assertEqual(result.writes, {})
        self.assertEqual(result.events, [])

    def test_validation_rejects_every_side_effect_and_unknown_syscalls(self):
        reader, code_reader = Mock(), Mock()
        for number in (
            sc.SYS_SSTORE, sc.SYS_CALL, sc.SYS_LOG, sc.SYS_BALANCE,
            sc.SYS_TRANSFER, 0, 18, 0x7ff,
        ):
            with self.subTest(number=number):
                code = assemble(addi(10, 0, number), ecall(), addi(10, 0, 1))
                result = self.execute(code, sc.AA_VALIDATION, reader=reader,
                                      code_reader=code_reader)
                self.assertFalse(result.success)
                self.assertEqual(result.writes, {})
                self.assertEqual(result.events, [])
        reader.assert_not_called()
        code_reader.assert_not_called()

    def test_native_execution_can_write(self):
        code = assemble(addi(11, 0, 1), addi(12, 0, 2),
                        addi(10, 0, sc.SYS_SSTORE), ecall())
        result = self.execute(code, sc.AA_EXECUTION)
        self.assertTrue(result.success)
        self.assertEqual(result.writes, {sc.storage_key(ADDRESS, 1): 2})

    def test_validation_is_gas_bounded(self):
        code = assemble(addi(10, 0, sc.SYS_SIGVERIFY), ecall(), addi(10, 0, 1))
        result = self.execute(code, sc.AA_VALIDATION, gas=1000)
        self.assertFalse(result.success)
        self.assertEqual(result.gas_used, 1000)

    def test_invalid_phase(self):
        with self.assertRaises(ValueError):
            self.execute(PHASE, 3)
