# SPDX-License-Identifier: GPL-3.0-or-later
"""Coverage for local signing and read-only Smart Account RPC methods."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import chain
import db
import identity
import rpc
import smartcontract
from smart_rpc import RpcController


class TestRpcController(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self.temp.cleanup)
        self.wallet = identity.Wallet.generate()
        self.wallet.save(str(Path(self.temp.name) / "wallet.pem"))
        self.controller = RpcController(self.temp.name, "http://127.0.0.1:8545")

    def test_missing_key_does_not_create_wallet(self):
        path = Path(self.temp.name) / "absent"
        with self.assertRaisesRegex(ValueError, "wallet not found"):
            RpcController(str(path), "http://127.0.0.1:8545")
        self.assertFalse(path.exists())

    def test_submission_locally_signed(self):
        recipient = b"r" * 20
        with patch.object(self.controller, "_rpc") as request:
            request.side_effect = [hex(smartcontract.CHAIN_ID), "0x2", "txid"]
            self.assertEqual(self.controller.call(recipient.hex(), b"operation", 300_000), "txid")
            method, params = request.call_args.args
            self.assertEqual(method, "dochacoin_sendRawTransaction")
            tx = chain.Transaction.deserialize(bytes.fromhex(params[0][2:]))
            self.assertTrue(tx.verify())
            self.assertEqual(tx.sender, self.wallet.address)
            self.assertEqual(tx.receiver, recipient)
            self.assertEqual((tx.kind, tx.data, tx.gas, tx.nonce), (2, b"operation", 300_000, 2))

    def test_wrong_network_rejected(self):
        with patch.object(self.controller, "_rpc", return_value="0x0") as request:
            with self.assertRaisesRegex(ValueError, "chain ID differs"):
                self.controller.submit_transfer("01" * 20, 1)
            request.assert_called_once_with("dochacoin_chainId", [])

    def test_simulation_provides_local_caller(self):
        with patch.object(self.controller, "_rpc", return_value="0x0001") as request:
            self.assertEqual(self.controller.aa_simulate("01" * 20, b"\x00", 500_000), b"\x00\x01")
            method, params = request.call_args.args
            self.assertEqual(method, "dochacoin_call")
            self.assertEqual(params[0]["from"], self.wallet.address.hex())


class TestSmartAccountRpcMethods(unittest.IsolatedAsyncioTestCase):
    async def test_activation_height(self):
        server = rpc.RPCServer(Mock())
        with (
            patch.object(chain, "blockchain", [Mock()]),
            patch.object(chain, "AA_ACTIVATION_HEIGHT", 2),
        ):
            self.assertFalse(await server._dispatch("dochacoin_aaActive", []))
            chain.blockchain.append(Mock())
            self.assertTrue(await server._dispatch("dochacoin_aaActive", []))

    async def test_simulation_off_event_loop_and_explicit_caller(self):
        server = rpc.RPCServer(Mock())
        caller = b"c" * 20
        address = b"a" * 20
        thread_id = threading.get_ident()

        def simulate(*args, **kwargs):
            self.assertNotEqual(threading.get_ident(), thread_id)
            self.assertEqual(args[2], caller)
            return smartcontract.CallResult(True, 1, 100, return_data=b"\x01")

        with (
            patch.object(db, "read_code", return_value=b"code"),
            patch.object(smartcontract, "execute_contract", side_effect=simulate),
        ):
            self.assertEqual(await server._dispatch("dochacoin_call", [{
                "to": address.hex(), "from": caller.hex(), "data": "0x00",
            }]), "0x01")


if __name__ == "__main__":
    unittest.main()
