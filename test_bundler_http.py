# SPDX-License-Identifier: GPL-3.0-or-later
"""Real JSON-RPC, contract execution, sponsor settlement and bundle receipt."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

import aa
import bundler
import chain
import cli
import db
import identity
import node
import paymaster_cli
import rpc
import smartcontract as sc
from aa_pool import Bundler
from c_sdk.smart_account import batch, build_account, call
from smart_rpc import RpcController


class BundlerHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_zero_balance_wallet(self):
        with (
            tempfile.TemporaryDirectory() as payer_dir,
            tempfile.TemporaryDirectory() as sponsor_dir,
        ):
            payer = node.NodeController(payer_dir, 0, [])
            sponsor = node.NodeController(sponsor_dir, 0, [])
            owner = identity.Wallet.generate()
            account, code = await asyncio.to_thread(build_account, owner.public_key, bytes(32))
            entry, paymaster = await asyncio.to_thread(
                aa.build_paymaster, sponsor.wallet.public_key
            )
            target = sc.assemble(sc.addi(11, 0, 1), sc.addi(10, 0, sc.SYS_RETURN), sc.ecall())
            target_addr = sc.contract_address(target)
            codes = {entry: paymaster, account.address: code, target_addr: target}
            state = {
                db.balance_db_key(payer.wallet.address): 1_000_000,
                db.balance_db_key(entry): 2_000_000,
            }
            pending = []
            blocks = [chain.Block()]
            server = rpc.RPCServer(payer, port=0)
            await server.start()
            self.addAsyncCleanup(server.stop)
            url = f"http://127.0.0.1:{server.runner.addresses[0][1]}"
            client = RpcController(payer_dir, url)
            pool = Bundler(client, entry.hex(), sponsor.wallet.public_key.hex())

            def read(key):
                return state.get(key, 0)

            with (
                patch.object(chain, "AA_ACTIVATION_HEIGHT", 1),
                patch.object(chain, "AA_V2_ACTIVATION_HEIGHT", 1),
                patch.object(chain, "blockchain", blocks),
                patch.object(chain, "mempool", pending),
                patch.object(db, "read_code", codes.get),
                patch.object(db, "read_nonce", lambda _: 0),
                patch.object(db, "read_balance", lambda key: read(db.balance_db_key(key))),
                patch.object(db, "read_raw", read),
                patch("p2p.broadcast_transaction"),
                patch.object(rpc, "RATE_LIMITER", rpc.RateLimiter()),
            ):
                body = batch(0, [call(target_addr, 30_000)])
                args = cli.parse_wallet_args(
                    [
                        "wallet",
                        "paymaster",
                        "sponsor",
                        entry.hex(),
                        payer.wallet.address.hex(),
                        account.address.hex(),
                        account.domain.hex(),
                        body.hex(),
                        account.approve(body, owner).hex(),
                        "--fee",
                        "1000000",
                    ]
                )
                with patch("builtins.input", return_value="y"), redirect_stderr(io.StringIO()):
                    op = await asyncio.to_thread(
                        paymaster_cli.grant, RpcController(sponsor_dir, url), args
                    )
                async with TestClient(TestServer(bundler.create_app(pool, 60))) as http:

                    async def request(method, *params):
                        response = await http.post(
                            "/",
                            json={
                                "jsonrpc": "2.0",
                                "method": "docha_" + method,
                                "params": params,
                                "id": 1,
                            },
                        )
                        return await response.json()

                    grant = op.to_dict()
                    bad = {**grant, "fee": op.fee - 1}
                    self.assertIn("error", await request("sendUserOperation", bad))
                    estimate = await request("estimateUserOperationGas", grant)
                    self.assertLess(estimate["result"]["estimatedGas"], op.fee)
                    relay_args = cli.parse_wallet_args(
                        [
                            "wallet",
                            "account",
                            "relay",
                            "--bundler",
                            str(http.make_url("/")),
                        ]
                    )
                    output = io.StringIO()
                    with (
                        patch("sys.stdin", io.StringIO(json.dumps(grant))),
                        redirect_stdout(output),
                    ):
                        rc = await asyncio.to_thread(cli.run_wallet_command, relay_args, "")
                    self.assertEqual(rc, 0)
                    key = output.getvalue().strip()
                    self.assertEqual(key, op.digest().hex())
                    self.assertIsNone((await request("getUserOperationReceipt", key))["result"])
                    txid = await asyncio.to_thread(pool.flush)
                    self.assertEqual(len(pending), 1)
                    # Replay the same pending tx against a later block before
                    # applying it on time. An expired grant cannot pay the relayer.
                    expired = chain.Block(
                        transactions=pending.copy(), height=op.valid_until + 1, miner=b"m" * 20
                    )
                    lost, _, nonces, failed = chain._execute_block(
                        expired, read, lambda _: 0, codes.get
                    )
                    self.assertEqual(failed[0][0], 1)
                    self.assertEqual(nonces[payer.wallet.address], 1)
                    self.assertEqual(lost[db.balance_db_key(payer.wallet.address)], 0)
                    self.assertNotIn(db.balance_db_key(entry), lost)
                    self.assertEqual(lost[db.balance_db_key(expired.miner)],
                                     chain.BLOCK_REWARD + op.fee)
                    block = chain.Block(transactions=pending.copy(), height=1, miner=b"m" * 20)
                    changes, _, _, results = chain._execute_block(
                        block, read, lambda _: 0, codes.get
                    )
                    tx = block.transactions[0]
                    tx.status, tx.gas_left, tx.return_data = results[0][:3]
                    self.assertEqual(tx.status, 0)
                    self.assertEqual(tx.sender, payer.wallet.address)
                    self.assertEqual(changes[db.balance_db_key(entry)], 1_000_000)
                    self.assertEqual(changes[db.balance_db_key(payer.wallet.address)], 1_000_000)
                    self.assertEqual(
                        changes[db.balance_db_key(block.miner)], chain.BLOCK_REWARD + 1_000_000
                    )
                    self.assertNotIn(db.balance_db_key(account.address), changes)
                    self.assertNotIn(db.balance_db_key(owner.address), changes)
                    blocks.append(block)
                    pending.clear()
                    receipt = (await request("getUserOperationReceipt", key))["result"]
                    self.assertTrue(receipt["success"])
                    self.assertEqual(receipt["transactionHash"], txid)
