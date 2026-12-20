# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay signed v4 transactions at genesis and the first block."""

import unittest

import chain
import identity
from c_sdk.smart_account import batch, build_account, transfer


class AccountBlockTest(unittest.TestCase):
    def test_deploy_fund_execute_replay(self):
        owner = identity.Wallet.generate()
        payer = identity.Wallet.generate()
        receiver = bytes(range(20))
        account, code = build_account(owner.public_key, bytes(32))
        body = batch(0, [transfer(receiver, 30), transfer(receiver, 15)])
        data = account.encode(body, [account.approve(body, owner)])
        gas = 1_000_000
        txs = [
            chain.Transaction(payer.address, bytes(20), 0, kind=1, data=code),
            chain.Transaction(payer.address, account.address, 100, nonce=1),
            *(chain.Transaction(payer.address, account.address, 0, kind=2, nonce=n,
                                data=data, gas=gas) for n in (2, 3)),
        ]
        block = chain.Block(transactions=[tx.signed(payer) for tx in txs], height=0)
        initial = {chain.balance_key(payer.address): 100 + 2 * gas}

        def replay():
            return chain._execute_block(block, lambda key: initial.get(key, 0),
                                        lambda _: 0, lambda _: None)

        storage, _, _, results = replay()
        self.assertEqual([r[0] for r in results], [0, 0, 1, 1])
        self.assertEqual(storage[chain.balance_key(account.address)], 100)
        block.height = 1
        storage, codes, nonces, results = replay()
        self.assertEqual(replay(), (storage, codes, nonces, results))
        self.assertEqual([r[0] for r in results], [0, 0, 0, 1])
        self.assertEqual(storage[chain.balance_key(account.address)], 55)
        self.assertEqual(storage[chain.balance_key(receiver)], 45)
        self.assertEqual(storage[chain.balance_key(payer.address)], 0)
        self.assertEqual(nonces[payer.address], 4)
        self.assertEqual(codes[account.address], code)
