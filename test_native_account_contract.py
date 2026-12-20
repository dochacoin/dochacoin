# SPDX-License-Identifier: GPL-3.0-or-later
"""DVM tests for the reference native AA account."""

import unittest

import db
import identity
import smartcontract as sc
from c_sdk.build import SDK_ROOT
from c_sdk.smart_account import compile_address


class NativeAccountContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = identity.Wallet.generate()
        cls.next_owner = identity.Wallet.generate()
        cls.session = identity.Wallet.generate()
        cls.guardians = [identity.Wallet.generate() for _ in range(3)]
        owner_bytes = ",".join(map(str, cls.owner.public_key))
        src = (SDK_ROOT / "examples" / "native_account" / "main.c").read_text()
        cls.address, cls.code = compile_address(f"#define INITIAL_OWNER_BYTES {owner_bytes}\n{src}")
        cls.target = b"t" * 20
        cls.payer = b"p" * 20

    def setUp(self):
        self.state = {db.balance_db_key(self.address): 100}

    def run_phase(self, data, phase, *, height=2, payer=None):
        return sc.execute_contract(
            self.code, self.address, self.payer if payer is None else payer,
            data, 2_000_000, lambda key: self.state.get(key, 0),
            lambda target: sc.assemble(
                sc.addi(11, 0, 1), sc.addi(10, 0, sc.SYS_RETURN), sc.ecall()
            ) if target == self.target else None,
            native_balances=True, block_height=height, aa_phase=phase,
        )

    def validate(self, action, *signers, height=2, payer=None):
        digest = bytes(range(32))
        proof = b"".join(w.public_key + w.sign(digest) for w in signers)
        data = digest + len(action).to_bytes(4, "little") + action + proof
        result = self.run_phase(data, 1, height=height, payer=payer)
        self.assertEqual(result.writes, {})
        return result.success

    def execute(self, action):
        result = self.run_phase(action, 2)
        self.assertTrue(result.success)
        self.state.update(result.writes)

    def test_transfer_rotate_and_ordinary_bypass(self):
        action = b"\x01" + self.target + (10).to_bytes(32, "little")
        self.assertFalse(self.run_phase(action, 0).success)
        self.assertFalse(self.validate(action, self.next_owner))
        self.assertTrue(self.validate(action, self.owner))
        self.execute(action)
        self.assertEqual(self.state[db.balance_db_key(self.address)], 90)
        self.assertEqual(self.state[db.balance_db_key(self.target)], 10)
        self.execute(b"\x03" + self.next_owner.public_key)
        self.assertFalse(self.validate(action, self.owner))
        self.assertTrue(self.validate(action, self.next_owner))

    def test_session_scope_and_expiry(self):
        selector = b"test"
        setup = (b"\x04" + self.session.public_key + self.target + selector
                 + (5).to_bytes(4, "little") + (50_000).to_bytes(4, "little"))
        self.assertTrue(self.validate(setup, self.owner))
        self.execute(setup)
        action = b"\x02" + self.target + (40_000).to_bytes(4, "little") + selector
        self.assertTrue(self.validate(action, self.session, height=5))
        self.assertFalse(self.validate(action, self.session, height=6))
        self.assertFalse(self.validate(action, self.session, payer=self.address))
        self.assertFalse(self.validate(action[:-4] + b"evil", self.session))
        self.assertFalse(self.validate(action[:1] + bytes(20) + action[21:], self.session))
        self.assertFalse(self.validate(action[:21] + (60_000).to_bytes(4, "little")
                                       + selector, self.session))
        self.assertFalse(self.validate(b"\x03" + self.next_owner.public_key, self.session))
        self.execute(action)
        self.execute(b"\x05")
        self.assertFalse(self.validate(action, self.session))

    def test_guardian_recovery(self):
        guardians = b"".join(g.public_key for g in self.guardians)
        self.assertFalse(self.validate(b"\x06\x02\x02" + self.guardians[0].public_key * 2,
                                       self.owner))
        self.assertFalse(self.validate(b"\x06\x01\x01" + bytes(32), self.owner))
        self.execute(b"\x06\x02\x03" + guardians)
        action = b"\x07" + self.next_owner.public_key
        self.assertFalse(self.validate(action, self.owner))
        self.assertFalse(self.validate(action, self.guardians[0]))
        self.assertFalse(self.validate(action, self.guardians[0], self.guardians[0]))
        self.assertTrue(self.validate(action, *self.guardians[:2]))
        self.execute(action)
        self.assertFalse(self.validate(action, *self.guardians[:2]))
        self.assertTrue(self.validate(b"\x05", self.next_owner))
        self.assertFalse(self.validate(b"\x05", self.owner))
