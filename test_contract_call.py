# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

import smartcontract as sc
from smartcontract import addi, assemble, ecall


def invoke(limit=100):
    return assemble(addi(10, 0, sc.SYS_CALL), addi(11, 0, 512),
                    addi(12, 0, 0), addi(13, 0, 0), addi(14, 0, limit),
                    addi(16, 0, 640), ecall())


REVERT = assemble(addi(10, 0, sc.SYS_REVERT), ecall())
WRITE_LOG = assemble(
    addi(10, 0, sc.SYS_SSTORE), addi(11, 0, 1), addi(12, 0, 7), ecall(),
    addi(10, 0, sc.SYS_LOG), addi(12, 0, 0), addi(14, 0, 0), ecall(),
)


class TestCall(unittest.TestCase):
    def execute(self, parent, child):
        return sc.execute_contract(parent, b"A" * 20, b"B" * 20,
                                   reader=lambda key: 0, code_reader=lambda addr: child)

    def test_commit_and_rollback(self):
        result = self.execute(invoke(), WRITE_LOG)
        self.assertEqual(result.result, 1)
        self.assertEqual(result.writes, {sc.storage_key(bytes(20), 1): 7})
        self.assertEqual(result.events, [([], b"")])
        self.assertEqual(result.gas_used, sc.CALL_BASE_GAS + 14 + 16)
        failed = self.execute(invoke(), WRITE_LOG + REVERT)
        self.assertEqual(failed.result, 0)
        self.assertEqual(failed.gas_used, sc.CALL_BASE_GAS + 14 + 100)
        aborted = self.execute(invoke() + REVERT, WRITE_LOG)
        self.assertFalse(aborted.success)
        for run in (failed, aborted):
            self.assertEqual((run.writes, run.events), ({}, []))

    def test_gas_and_depth(self):
        result = self.execute(invoke(10), WRITE_LOG)
        self.assertEqual(result.result, 0)
        self.assertEqual(result.writes, {})
        self.assertEqual(result.gas_used, sc.CALL_BASE_GAS + 14 + 10)
        recursive = invoke(-1)
        result = self.execute(recursive, recursive)
        self.assertTrue(result.success)
        self.assertEqual(result.gas_used, sc.MAX_CALL_DEPTH * (sc.CALL_BASE_GAS + 14))

    def test_reentry_reads_pending_slot(self):
        # At entry, read slot 1. If already set, return it immediately.
        read = assemble(addi(11, 0, 1), addi(10, 0, sc.SYS_SLOAD), ecall(),
                        sc.beq(10, 0, 16), addi(11, 10, 0),
                        addi(10, 0, sc.SYS_RETURN), ecall())
        code = read + WRITE_LOG + invoke() + assemble(sc.lw(10, 16))
        result = sc.execute_contract(code, bytes(20), b"B" * 20, reader=lambda key: 0,
                                     code_reader={bytes(20): code}.get)
        self.assertEqual(result.result, 7)
        self.assertEqual(result.events, [([], b"")])
