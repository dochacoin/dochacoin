# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the same wallet through HTTP and the in-process controller."""

import asyncio
import tempfile
import unittest
from unittest.mock import patch

import chain
import db
import node
import rpc
from smart_rpc import RpcController
from smart_wallet import SmartWallet


class WalletIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_http_and_local_wallet(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as second:
            controller = node.NodeController(home, 0, [])
            cosigner = node.NodeController(second, 0, [])
            server = rpc.RPCServer(controller, port=0)
            await server.start()
            try:
                port = server.runner.addresses[0][1]
                remote = RpcController(home, f"http://127.0.0.1:{port}")
                await asyncio.to_thread(self.exercise, controller, cosigner, remote)
            finally:
                await server.stop()

    def exercise(self, controller, cosigner, remote):
        payer = controller.wallet.address
        balances = {db.balance_db_key(payer): 10_000_000}
        codes = {}
        nonces = {}
        pending = []

        def read(key):
            return balances.get(key, 0)

        def confirm():
            block = chain.Block(transactions=pending, height=1)
            state, code, updated, results = chain._execute_block(
                block, read, lambda key: nonces.get(key, 0), codes.get,
            )
            self.assertEqual([r[0] for r in results], [0])
            balances.update(state)
            codes.update(code)
            nonces.update(updated)
            pending.clear()

        local = SmartWallet(controller)
        cli = SmartWallet(remote)
        other = SmartWallet(cosigner)
        with (
            patch.object(chain, "AA_ACTIVATION_HEIGHT", 0),
            patch.object(chain, "mempool", pending),
            patch.object(db, "read_code", codes.get),
            patch.object(db, "read_nonce", lambda key: nonces.get(key, 0)),
            patch.object(db, "read_balance", lambda key: read(db.balance_db_key(key))),
            patch.object(db, "read_raw", read),
            patch("p2p.broadcast_transaction"),
            patch.object(rpc, "RATE_LIMITER", rpc.RateLimiter()),
        ):
            with patch.object(chain, "AA_ACTIVATION_HEIGHT", None), self.assertRaises(ValueError):
                cli.create()
            address = cli.create()
            self.assertEqual(local.addresses(), [address])
            self.assertFalse(local.info(address)["deployed"])
            with self.assertRaises(ValueError):
                cli.fund(address, 20)
            confirm()
            cli.fund(address, 100)
            confirm()
            info = cli.info(address)
            self.assertEqual(info["balance"], 100)
            self.assertEqual(info["nonce"], 0)
            other.import_account(address, info["domain"])
            target = cosigner.wallet.address.hex()
            with self.assertRaises(ValueError):
                cli.send(address, target, 101)
            self.assertFalse(pending)
            cli.send(address, target, 10)
            confirm()
            keys = [controller.wallet.public_key.hex(), cosigner.wallet.public_key.hex()]
            local.rotate(address, 2, keys)
            confirm()
            body = cli.prepare(address, [{"to": target, "amount": 20}])
            self.assertEqual(cli.describe(body)["nonce"], 2)
            signatures = [local.approve(address, body), other.approve(address, body)]
            with self.assertRaises(ValueError):
                cli.submit(address, body, signatures[:1])
            cli.submit(address, body, signatures)
            confirm()
            self.assertEqual(local.info(address)["balance"], 70)
            self.assertEqual(controller.balance(target), 30)
            with self.assertRaises(ValueError):
                local.approve(address, body)

    def test_review(self):
        from c_sdk.smart_account import batch, call, rotate

        body = batch(2, [call(bytes(20), 50_000, b"abc")]).hex()
        self.assertEqual(SmartWallet.describe(body)["actions"][0]["data"], "616263")
        rotation = rotate(1, 1, [bytes(range(32))]).hex()
        self.assertEqual(SmartWallet.describe(rotation)["owners"], [bytes(range(32)).hex()])
        for invalid in (body[:-2], body + "00", "ff", "03", "030000000000"):
            with self.assertRaises(ValueError):
                SmartWallet.describe(invalid)
