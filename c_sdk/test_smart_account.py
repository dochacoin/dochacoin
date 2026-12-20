# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end tests for the C smart account running in DVM."""

import unittest
from unittest.mock import patch

import db
import identity
import smartcontract as sc
from c_sdk.smart_account import batch, build_account, call, rotate, transfer


class TestSmartAccount(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = identity.Wallet.generate()
        cls.other = identity.Wallet.generate()
        cls.third = identity.Wallet.generate()
        cls.account, cls.code = build_account(cls.owner.public_key, b"s" * 32)

    def setUp(self):
        self.recipient = b"r" * 20
        self.state = {db.balance_db_key(self.account.address): 100}
        self.contracts = {self.account.address: self.code}

    def run_wallet(self, data, *, success=True, native_balances=True):
        result = sc.execute_contract(
            self.code, self.account.address, b"p" * 20, data, 2_000_000,
            reader=lambda key: self.state.get(key, 0),
            code_reader=self.contracts.get, native_balances=native_balances,
        )
        self.assertEqual(success, result.success, result)
        if success:
            self.state.update(result.writes)
            return int.from_bytes(result.return_data, "big")
        self.assertEqual(result.writes, {})
        return None

    def signed(self, body, *owners):
        return self.account.encode(body, [self.account.approve(body, owner) for owner in owners])

    def balance(self, address):
        return self.state.get(db.balance_db_key(address), 0)

    def test_initial_owner_transfer_and_replay(self):
        self.assertEqual(self.run_wallet(b"\x00"), 0)
        self.assertEqual(self.run_wallet(b"\x01"), 1)
        self.assertEqual(self.run_wallet(b"\x02"), 1)
        body = batch(0, [transfer(self.recipient, 20)])
        self.run_wallet(self.signed(body, self.other), success=False)
        data = self.signed(body, self.owner)
        self.run_wallet(data[:-1], success=False)
        self.run_wallet(data, native_balances=False, success=False)
        with patch.object(sc, "CHAIN_ID", sc.CHAIN_ID + 1):
            self.run_wallet(data, success=False)
        self.run_wallet(data)
        self.assertEqual(self.balance(self.account.address), 80)
        self.assertEqual(self.balance(self.recipient), 20)
        self.run_wallet(data, success=False)
        self.assertEqual(self.run_wallet(b"\x00"), 1)

    def test_rotate_and_multisig(self):
        body = rotate(0, 2, [self.owner.public_key, self.other.public_key, self.third.public_key])
        self.run_wallet(self.signed(body, self.owner))
        self.assertEqual(self.run_wallet(b"\x01"), 2)
        self.assertEqual(self.run_wallet(b"\x02"), 3)

        body = batch(1, [transfer(self.recipient, 30)])
        self.run_wallet(self.signed(body, self.owner), success=False)
        duplicate = self.account.approve(body, self.owner)
        self.run_wallet(body + duplicate + duplicate, success=False)
        self.run_wallet(self.signed(body, self.other, self.third))
        self.assertEqual(self.balance(self.recipient), 30)

        body = rotate(2, 1, [self.third.public_key])
        self.run_wallet(self.signed(body, self.owner, self.other))
        self.assertEqual(self.run_wallet(b"\x01"), 1)
        body = batch(3, [transfer(self.recipient, 10)])
        self.run_wallet(self.signed(body, self.owner), success=False)
        self.run_wallet(self.signed(body, self.third))
        self.assertEqual(self.balance(self.recipient), 40)

    def test_atomic_batch_and_nested_call(self):
        target = b"t" * 20
        self.contracts[target] = sc.assemble(sc.addi(10, 0, sc.SYS_REVERT), sc.ecall())
        body = batch(0, [transfer(self.recipient, 20), call(target, 30_000, b"")])
        before = dict(self.state)
        self.run_wallet(self.signed(body, self.owner), success=False)
        self.assertEqual(self.state, before)
        self.assertEqual(self.run_wallet(b"\x00"), 0)
        self.contracts[target] = sc.assemble(
            sc.addi(11, 0, 1), sc.addi(10, 0, sc.SYS_RETURN), sc.ecall(),
        )
        self.run_wallet(self.signed(body, self.owner))
        self.assertEqual(self.balance(self.recipient), 20)
        self.assertEqual(self.run_wallet(b"\x00"), 1)

    def test_recursive_signed_call_reverts(self):
        inner = batch(1, [transfer(self.recipient, 40)])
        outer = batch(0, [
            transfer(self.recipient, 20),
            call(self.account.address, 400_000, self.signed(inner, self.owner)),
        ])
        self.run_wallet(self.signed(outer, self.owner), success=False)
        self.assertEqual(self.run_wallet(b"\x00"), 0)
        self.assertEqual(self.balance(self.recipient), 0)
        self.assertEqual(self.balance(self.account.address), 100)


if __name__ == "__main__":
    unittest.main()
