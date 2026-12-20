# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

import db
import smartcontract as sc
from smartcontract import addi, assemble, ecall, lw, sw

SENDER = b"A" * 20
RECIPIENT = bytes(20)
CALLER = b"B" * 20
SENDER_KEY = db.balance_db_key(SENDER)
RECIPIENT_KEY = db.balance_db_key(RECIPIENT)


def transfer(amount):
    return assemble(
        addi(11, 0, 512), addi(12, 0, 640),
        addi(5, 0, amount), sw(5, 12),
        addi(10, 0, sc.SYS_TRANSFER), ecall(),
    )


def balance():
    return assemble(
        addi(11, 0, 512), addi(12, 0, 768),
        addi(10, 0, sc.SYS_BALANCE), ecall(), lw(10, 12),
    )


REVERT = assemble(addi(10, 0, sc.SYS_REVERT), ecall())


class TestNativeBalances(unittest.TestCase):
    def execute(self, code, sender_balance=10, recipient_balance=5, **kwargs):
        state = {SENDER_KEY: sender_balance, RECIPIENT_KEY: recipient_balance}
        kwargs.setdefault("native_balances", True)
        return sc.execute_contract(code, SENDER, CALLER, reader=lambda k: state.get(k, 0),
                                   **kwargs)

    def test_transfer_and_balance_read_pending_overlay(self):
        result = self.execute(transfer(7) + balance())
        self.assertTrue(result.success)
        self.assertEqual(result.result, 12)
        self.assertEqual(result.writes, {SENDER_KEY: 3, RECIPIENT_KEY: 12})

    def test_transfer_full_uint256(self):
        amount = (1 << 128) + 7
        high_word = assemble(addi(11, 0, 512), addi(12, 0, 640),
                             addi(5, 0, 1), sw(5, 12, 16))
        result = self.execute(high_word + transfer(7), sender_balance=amount)
        self.assertEqual(result.writes, {SENDER_KEY: 0, RECIPIENT_KEY: amount + 5})

    def test_insufficient_balance_overflow_and_self_transfer(self):
        for sender_balance, recipient_balance in [(6, 0), (10, sc.MASK256)]:
            with self.subTest(sender_balance=sender_balance, recipient_balance=recipient_balance):
                result = self.execute(transfer(7), sender_balance, recipient_balance)
                self.assertTrue(result.success)
                self.assertEqual((result.result, result.writes), (0, {}))
        state = {RECIPIENT_KEY: sc.MASK256}
        result = sc.execute_contract(transfer(7), RECIPIENT, CALLER,
                                     reader=lambda k: state.get(k, 0), native_balances=True)
        self.assertEqual((result.result, result.writes), (1, {}))

    def test_revert_out_of_gas_and_inactive(self):
        reverted = self.execute(transfer(7) + REVERT)
        depleted = self.execute(transfer(7), gas=sc.TRANSFER_BASE_GAS)
        disabled = self.execute(transfer(7), native_balances=False)
        self.assertFalse(reverted.success)
        self.assertFalse(depleted.success)
        self.assertTrue(disabled.success)
        self.assertEqual(disabled.result, 0)
        for result in (reverted, depleted, disabled):
            self.assertEqual(result.writes, {})

    def test_nested_call_uses_same_feature_gate_and_outer_overlay(self):
        invoke = assemble(
            addi(10, 0, sc.SYS_CALL), addi(11, 0, 512), addi(12, 0, 0),
            addi(13, 0, 0), addi(14, 0, -1), addi(16, 0, 896), ecall(),
            lw(10, 16),
        )
        # Child reads the parent's pending transfer and returns that balance.
        result = self.execute(transfer(7) + invoke, code_reader=lambda _: balance())
        self.assertEqual(result.result, 12)
        self.assertEqual(result.writes, {SENDER_KEY: 3, RECIPIENT_KEY: 12})
        disabled = self.execute(transfer(7) + invoke, code_reader=lambda _: balance(),
                                native_balances=False)
        self.assertEqual((disabled.result, disabled.writes), (0, {}))

    def test_child_transfer_and_nested_rollback(self):
        child = transfer(7) + assemble(
            addi(5, 0, 42), sw(5, 11), addi(10, 0, sc.SYS_TRANSFER), ecall(),
        )
        invoke = assemble(
            addi(10, 0, sc.SYS_CALL), addi(11, 0, 512), addi(12, 0, 0),
            addi(13, 0, 0), addi(14, 0, -1), addi(16, 0, 896), ecall(),
        )
        destination_key = db.balance_db_key(bytes([42]) + bytes(19))
        result = self.execute(transfer(7) + invoke, code_reader=lambda _: child)
        self.assertEqual(result.writes, {SENDER_KEY: 3, RECIPIENT_KEY: 5,
                                         destination_key: 7})
        reverted = self.execute(transfer(7) + invoke, code_reader=lambda _: child + REVERT)
        self.assertEqual(reverted.writes, {SENDER_KEY: 3, RECIPIENT_KEY: 12})
        aborted = self.execute(transfer(7) + invoke + REVERT, code_reader=lambda _: child)
        self.assertEqual(aborted.writes, {})
