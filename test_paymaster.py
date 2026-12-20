# SPDX-License-Identifier: GPL-3.0-or-later
"""Compiled EntryPoint and smart account integration tests."""

import unittest
from dataclasses import replace

import aa
import db
import identity
import smartcontract as sc
from c_sdk.smart_account import batch, build_account, transfer


class TestPaymaster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sponsor = identity.Wallet.generate()
        cls.bundler = identity.Wallet.generate()
        cls.owner = identity.Wallet.generate()
        cls.stranger = identity.Wallet.generate()
        cls.entry_point, cls.paymaster_code = aa.build_paymaster(cls.sponsor.public_key)
        cls.account, cls.account_code = build_account(cls.owner.public_key, bytes(32))

    def setUp(self):
        self.recipient = b"r" * 20
        self.deposit = 5_000_000
        self.state = {
            db.balance_db_key(self.entry_point): self.deposit,
            db.balance_db_key(self.account.address): 100,
        }
        self.contracts = {
            self.entry_point: self.paymaster_code,
            self.account.address: self.account_code,
        }

    def balance(self, address):
        return self.state.get(db.balance_db_key(address), 0)

    def operation(self, nonce=0, amount=10, *, owner=None, valid_after=2, valid_until=10):
        body = batch(nonce, [transfer(self.recipient, amount)])
        calldata = self.account.encode(body, [self.account.approve(body, owner or self.owner)])
        return aa.UserOperation(
            self.entry_point, self.account.address, self.bundler.address,
            self.sponsor.public_key, calldata, valid_after, valid_until, 500_000, 1_000_000,
        ).sign(self.sponsor)

    def execute(self, data, *, caller=None, height=2, success=True, gas=3_000_000):
        result = sc.execute_contract(
            self.paymaster_code, self.entry_point, caller or self.bundler.address,
            data, gas, reader=lambda key: self.state.get(key, 0),
            code_reader=self.contracts.get, native_balances=True, block_height=height,
        )
        self.assertEqual(result.success, success, result)
        if success:
            self.assertEqual(result.return_data, (1).to_bytes(8, "big"))
            self.state.update(result.writes)
        else:
            self.assertEqual(result.writes, {})
            self.assertEqual(result.events, [])
        return result

    def test_bundle_pays_bundler_and_executes_both_operations(self):
        operations = [self.operation(0, 10), self.operation(1, 20)]
        payload = aa.encode_bundle(operations)
        result = self.execute(payload)
        self.assertEqual(result.events, [([op.digest()], b"") for op in operations])
        self.assertLess(result.gas_used, sum(op.fee for op in operations))
        self.assertEqual(self.balance(self.account.address), 70)
        self.assertEqual(self.balance(self.recipient), 30)
        self.assertEqual(self.balance(self.bundler.address), 2_000_000)
        self.assertEqual(self.balance(self.entry_point), self.deposit - 2_000_000)
        self.execute(payload, success=False)
        self.execute(aa.encode_bundle([operations[0]]), success=False)

    def test_grant_spent_even_if_target_does_not_enforce_nonce(self):
        target = sc.assemble(sc.addi(11, 0, 1), sc.addi(10, 0, sc.SYS_RETURN), sc.ecall())
        address = sc.contract_address(target)
        self.contracts[address] = target
        op = replace(self.operation(), account=address).sign(self.sponsor)
        payload = aa.encode_bundle([op])
        self.execute(payload)
        self.execute(payload, success=False)
        self.assertEqual(self.balance(self.bundler.address), op.fee)

    def test_atomic_revert_and_retry(self):
        first = self.operation(0, 10)
        invalid = self.operation(1, 100)
        before = self.state.copy()
        self.execute(aa.encode_bundle([first, invalid]), success=False)
        self.assertEqual(self.state, before)
        self.execute(aa.encode_bundle([first, self.operation(1, 30)]))
        self.assertEqual(self.balance(self.recipient), 40)

    def test_insufficient_deposit_rolls_back_wallet_and_fee(self):
        self.state[db.balance_db_key(self.entry_point)] = 1_500_000
        first = self.operation(0)
        second = self.operation(1)
        before = self.state.copy()
        self.execute(aa.encode_bundle([first, second]), success=False)
        self.assertEqual(self.state, before)
        self.state[db.balance_db_key(self.entry_point)] += 500_000
        self.execute(aa.encode_bundle([first, second]))
        self.assertEqual(self.balance(self.entry_point), 0)

    def test_reject_unauthorized_and_malformed_operations(self):
        operation = self.operation()
        encoded = aa.encode_bundle([operation])
        self.execute(encoded, caller=self.stranger.address, success=False)
        self.execute(encoded[:-1], success=False)
        self.execute(encoded + b"\x00", success=False)
        self.execute(encoded[:-1] + bytes([encoded[-1] ^ 1]), success=False)
        wrong_owner = self.operation(owner=self.stranger)
        self.execute(aa.encode_bundle([wrong_owner]), success=False)
        changed_fee = replace(operation, fee=operation.fee + 1)
        self.execute(b"\x01\x01" + changed_fee.unsigned() + operation.signature, success=False)
        self.execute(encoded)

    def test_height_interval_inclusive(self):
        operation = self.operation(valid_after=5, valid_until=10)
        payload = aa.encode_bundle([operation])
        self.execute(payload, height=4, success=False)
        self.execute(payload, height=11, success=False)
        self.execute(payload, height=5)
        self.execute(aa.encode_bundle([self.operation(1)]), height=10)

    def test_withdrawal(self):
        self.execute(aa.withdraw(100), success=False)
        self.execute(aa.withdraw(self.deposit + 1), caller=self.sponsor.address, success=False)
        self.execute(aa.withdraw(100), caller=self.sponsor.address, height=None, success=False)
        self.execute(aa.withdraw(100), caller=self.sponsor.address)
        self.assertEqual(self.balance(self.sponsor.address), 100)
        self.assertEqual(self.balance(self.entry_point), self.deposit - 100)


if __name__ == "__main__":
    unittest.main()
