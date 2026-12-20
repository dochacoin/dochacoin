# SPDX-License-Identifier: GPL-3.0-or-later
"""Native account transactions across DVM, v4 transport, mempool and RocksDB."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

import chain
import db
import identity
import native_account as aa
import node
import rpc
import smartcontract as sc
from smart_rpc import RpcController


class NativeChain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = identity.Wallet.generate()
        cls.account, cls.code = aa.build_account(cls.owner.public_key, bytes(range(32)))
        cls.other = identity.Wallet.generate()
        cls.target = cls.other.address
        cls.miner = b"m" * 20

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "_db", None))
        self.enterContext(patch.object(db, "DB_PATH", directory))
        self.addCleanup(db.close)
        self.enterContext(
            patch.multiple(
                chain,
                blockchain=[],
                mempool=[],
                _orphans={},
                AA_ACTIVATION_HEIGHT=1,
                AA_V2_ACTIVATION_HEIGHT=1,
                NATIVE_AA_ACTIVATION_HEIGHT=1,
            )
        )
        self.enterContext(patch("p2p.broadcast_block"))
        self.enterContext(patch("p2p.broadcast_transaction"))
        self.payer = node.NodeController(directory, 0, [])
        self.home = directory
        chain.create_genesis()
        db.write_code(self.account, self.code)
        db.write_balance(self.account, 5_000_000)
        db.write_balance(self.payer.wallet.address, 10_000_000)

    def tx(self, action, nonce=0, *signers, self_paid=False):
        payer = self.account if self_paid else self.payer.wallet.address
        intent = aa.unsigned(self.account, payer, nonce, action)
        proofs = [aa.approve(intent, wallet) for wallet in signers or [self.owner]]
        return aa.finalize(intent, proofs, self.payer.wallet)

    def execute(self, *txs, height=1):
        return chain._execute_block(
            chain.Block(
                transactions=list(txs),
                height=height,
                miner=self.miner,
            )
        )

    def test_activation_and_authentication(self):
        tx = self.tx(aa.transfer(self.target, 7))
        with patch.object(chain, "NATIVE_AA_ACTIVATION_HEIGHT", 2):
            self.assertFalse(chain.add_transaction(tx))
            self.assertIsNone(self.execute(tx))
            self.assertIsNotNone(self.execute(tx, height=2))
        bad = [
            self.tx(tx.data, 0, self.other),
            tx.signed(self.other),
            replace(tx, receiver=self.account).signed(self.other),
            replace(tx, data=aa.transfer(self.target, 8)).signed(self.payer.wallet),
            replace(tx, gas_price=2).signed(self.payer.wallet),
            replace(tx, gas=chain.NATIVE_VALIDATION_GAS).signed(self.payer.wallet),
            replace(tx, amount=1).signed(self.payer.wallet),
            replace(tx, additional_info=b"").signed(self.payer.wallet),
            replace(tx, additional_info=bytes(chain.MAX_NATIVE_PROOF + 1)).signed(
                self.payer.wallet
            ),
        ]
        for invalid in bad:
            self.assertFalse(chain.add_transaction(invalid))
            self.assertIsNone(self.execute(invalid))
        self.assertTrue(chain.on_tx_received(tx.to_dict()))
        self.assertFalse(chain.add_transaction(tx))
        self.assertEqual(chain.Transaction.deserialize(tx.serialize()), tx)
        with self.assertRaisesRegex(ValueError, "trailing"):
            chain.Transaction.deserialize(tx.serialize() + b"junk")
        self.assertEqual(chain.pending_spend(self.account), 0)
        self.assertEqual(chain.pending_spend(self.payer.wallet.address), tx.gas)
        self.assertEqual(chain.next_nonce(self.payer.wallet.address), 0)
        self.assertEqual(chain.next_nonce(self.account), 1)
        normal = chain.Transaction(self.payer.wallet.address, self.target, 8_000_001)
        self.assertFalse(chain.add_transaction(normal.signed(self.payer.wallet)))
        self.assertIsNone(self.execute(tx, tx))
        self.assertEqual(db.read_balance(self.target), 0)

    def test_self_fee_and_execution_revert(self):
        tx = self.tx(aa.transfer(self.target, 4_000_000), self_paid=True)
        state, _, nonces, results = self.execute(tx)
        self.assertEqual(results[0][0], 1)
        self.assertNotIn(db.balance_db_key(self.target), state)
        self.assertEqual(state[db.balance_db_key(self.account)], 3_000_000)
        self.assertEqual(state[db.balance_db_key(self.miner)], chain.BLOCK_REWARD + tx.gas)
        self.assertEqual(nonces, {self.account: 1})
        self.assertTrue(chain.add_transaction(tx))
        block = chain.mine_once(self.miner)
        self.assertEqual(block.transactions[0].status, 1)
        self.assertEqual(db.read_nonce(self.account), 1)
        self.assertFalse(chain.add_transaction(tx))
        self.assertTrue(
            chain.add_transaction(self.tx(aa.transfer(self.target, 1), 1, self_paid=True))
        )
        chain.mine_once(self.miner)
        self.assertEqual(db.read_balance(self.account), 999_999)
        self.assertEqual(db.read_balance(self.target), 1)

    def test_rotation_overlay_and_selection(self):
        rotate = self.tx(aa.rotate(self.other.public_key))
        stale = self.tx(aa.transfer(self.target, 2), 1)
        fresh = self.tx(stale.data, 1, self.other)
        self.assertIsNone(self.execute(rotate, stale))
        state, _, _, results = self.execute(rotate, fresh)
        self.assertEqual([r[0] for r in results], [0, 0])
        self.assertEqual(state[db.balance_db_key(self.target)], 2)
        self.assertTrue(chain.add_transaction(rotate))
        self.assertTrue(chain.add_transaction(stale))
        self.assertEqual(chain._select_mempool_txs(), ([rotate], [stale]))
        self.assertEqual(len(chain.mine_once(self.miner).transactions), 1)
        self.assertFalse(chain.add_transaction(stale))
        self.assertTrue(chain.add_transaction(fresh))

    def test_recovery_and_session_in_one_block(self):
        guardians = [identity.Wallet.generate() for _ in range(3)]
        setup = self.tx(aa.guardians(2, [w.public_key for w in guardians]))
        target_code = sc.assemble(sc.addi(11, 0, 1), sc.addi(10, 0, sc.SYS_RETURN), sc.ecall())
        target = sc.contract_address(target_code)
        db.write_code(target, target_code)
        session = self.tx(aa.session(self.other.public_key, target, b"test", 2, 30_000), 1)
        call = self.tx(aa.call(target, 30_000, b"test123"), 2, self.other)
        recover = self.tx(aa.recover(guardians[0].public_key), 3, *guardians[:2])
        self.assertIsNone(
            self.execute(
                setup,
                session,
                call,
                self.tx(
                    recover.data,
                    3,
                    guardians[0],
                ),
            )
        )
        self.assertIsNone(
            self.execute(setup, session, call, recover, self.tx(call.data, 4, self.other))
        )
        state, _, nonces, results = self.execute(
            setup,
            session,
            call,
            recover,
            self.tx(aa.transfer(self.target, 3), 4, guardians[0]),
        )
        self.assertEqual([r[0] for r in results], [0] * 5)
        self.assertEqual(nonces, {self.account: 5})
        self.assertEqual(state[db.balance_db_key(self.payer.wallet.address)], 0)

    def test_opt_in_and_ordinary_call_isolation(self):
        tx = self.tx(aa.transfer(self.target, 700))
        ordinary = chain.Transaction(
            self.payer.wallet.address, self.account, 0, kind=2, data=tx.data, gas=tx.gas
        ).signed(self.payer.wallet)
        self.assertEqual(self.execute(ordinary)[3][0][0], 1)
        db.write_code(self.account, self.code[: -len(chain.NATIVE_ACCOUNT_MARKER)])
        self.assertFalse(chain.add_transaction(tx))
        self.assertIsNone(self.execute(tx))

    def test_replay_from_genesis_preserves_payer_and_account_state(self):
        # Build a history that supplies all funds and code without test fixtures.
        db.write_balance(self.account, 0)
        db.write_balance(self.payer.wallet.address, 0)
        chain.mine_once(self.payer.wallet.address)
        self.assertEqual(self.payer.deploy(self.code.hex()), self.account.hex())
        self.payer.submit_transfer(self.account.hex(), 700)
        deployed = chain.mine_once(self.miner)
        self.assertEqual(len(deployed.transactions), 2)
        receipt = rpc.RPCServer(self.payer)._transaction_receipt_to_rpc(
            deployed.transactions[0], deployed, 0,
        )
        self.assertEqual(receipt["contractAddress"], self.account.hex())
        tx = self.tx(aa.transfer(self.target, 25))
        self.payer.submit_signed(tx)
        block = chain.mine_once(self.miner)
        self.assertEqual(block.transactions[0].status, 0)
        history = [chain.Block.deserialize(b.serialize()) for b in chain.blockchain]
        altered = replace(block, transactions=[replace(block.transactions[0], status=1)])
        self.assertFalse(chain._adopt_branch([*history[:-1], altered]))
        self.assertEqual(db.read_balance(self.target), 25)
        self.assertTrue(chain._adopt_branch(history))
        self.assertEqual(db.read_balance(self.account), 675)
        self.assertEqual(db.read_balance(self.target), 25)
        self.assertEqual(db.read_nonce(self.account), 1)
        self.assertEqual(db.read_nonce(self.payer.wallet.address), 2)
        self.assertEqual(db.read_balance(self.payer.wallet.address),
                         chain.BLOCK_REWARD - 700 - chain.tx_fee(tx))
        self.assertEqual(db.read_code(self.account), self.code)
        self.assertFalse(chain.add_transaction(tx))

    def test_live_rpc_to_mined_receipt(self):
        async def workflow():
            server = rpc.RPCServer(self.payer, port=0)
            await server.start()
            try:
                url = f"http://127.0.0.1:{server.runner.addresses[0][1]}"
                client = RpcController(self.home, url)
                self.assertTrue(await asyncio.to_thread(client.native_active))
                tx = self.tx(aa.transfer(self.target, 50))
                preview = await asyncio.to_thread(client.simulate_native, tx)
                self.assertTrue(preview["success"])
                self.assertEqual(int(preview["fee"], 16), chain.tx_fee(tx))
                self.assertGreater(int(preview["gasUsed"], 16), sc.SIGVERIFY_BASE_GAS)
                self.assertFalse(chain.mempool)
                self.assertEqual(db.read_nonce(self.account), 0)
                self.assertEqual(db.read_balance(self.target), 0)
                txid = await asyncio.to_thread(client.submit_signed, tx)
                block = await asyncio.to_thread(chain.mine_once, self.miner)
                self.assertEqual(block.transactions[0].hash(), tx.hash())
                receipt = await asyncio.to_thread(client.receipt, txid)
                self.assertEqual(receipt["status"], "0x1")
                self.assertEqual(receipt["from"], self.account.hex())
                self.assertEqual(receipt["feePayer"], self.payer.wallet.address.hex())
                self.assertEqual(await asyncio.to_thread(client.next_nonce, self.account.hex()), 1)
                self.assertEqual(db.read_balance(self.target), 50)
                self.assertEqual(db.read_balance(self.payer.wallet.address), 8_000_000)
                self.assertEqual(db.read_balance(self.account), 4_999_950)
                self.assertEqual(db.read_nonce(self.payer.wallet.address), 0)
                self.assertFalse(chain.mempool)
                self.assertEqual(chain.load_block(1).serialize(), block.serialize())
            finally:
                await server.stop()

        asyncio.run(workflow())
