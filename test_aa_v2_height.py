# SPDX-License-Identifier: GPL-3.0-or-later
"""AA v0.2 height context in execution, nested calls and RPC."""

import unittest
from unittest.mock import Mock, patch

import chain
import db
import identity
import rpc
import smartcontract as sc
from smartcontract import addi, assemble, ecall, lw

ADDRESS = b"a" * 20
CALLER = b"c" * 20
HEIGHT = assemble(addi(10, 0, sc.SYS_BLOCKHEIGHT), ecall())
INVOKE = assemble(
    addi(10, 0, sc.SYS_CALL), addi(11, 0, 512), addi(12, 0, 0),
    addi(13, 0, 0), addi(14, 0, -1), addi(16, 0, 896), ecall(),
    lw(10, 16),
)


class BlockHeightTest(unittest.TestCase):
    def test_block_execution_uses_actual_height(self):
        wallet = identity.Wallet.generate()
        code = HEIGHT + assemble(addi(11, 10, 0), addi(10, 0, sc.SYS_RETURN), ecall())
        address = sc.contract_address(code)
        tx = chain.Transaction(wallet.address, address, 0, kind=2,
                               gas=100_000, nonce=0).signed(wallet)
        with (
            patch.object(chain, "AA_ACTIVATION_HEIGHT", 2),
            patch.object(chain, "AA_V2_ACTIVATION_HEIGHT", 5),
            patch.object(chain, "blockchain", [Mock()] * 20),
        ):
            for height, expected in [(4, 0), (5, 5)]:
                block = chain.Block(transactions=[tx], height=height)
                replay = chain._execute_block(
                    block, lambda _: 1_000_000, lambda _: 0, lambda _: code,
                )
                self.assertIsNotNone(replay)
                self.assertEqual(int.from_bytes(replay[3][0][2], "big"), expected)

    def test_activation_requires_both_upgrades(self):
        with (
            patch.object(chain, "AA_ACTIVATION_HEIGHT", 3),
            patch.object(chain, "AA_V2_ACTIVATION_HEIGHT", 5),
        ):
            for height, expected in [(0, None), (4, None), (5, 5), (6, 6),
                                     (0xFFFFFFFF, 0xFFFFFFFF), (0x100000000, None)]:
                self.assertEqual(chain.aa_v2_block_height(height), expected)
            with patch.object(chain, "AA_ACTIVATION_HEIGHT", None):
                self.assertFalse(chain.aa_v2_enabled(5))

    def test_height_and_nested_height(self):
        for code in (HEIGHT, INVOKE):
            for enabled, height, expected in [(False, 123, 0), (True, None, 0),
                                               (True, 123, 123)]:
                result = sc.execute_contract(
                    code, ADDRESS, CALLER, reader=lambda _: 0,
                    code_reader=lambda _: HEIGHT, native_balances=enabled, block_height=height,
                )
                self.assertTrue(result.success)
                self.assertEqual(result.result, expected)

    def test_invalid_height_rejected(self):
        for height in (0, -1, 0x100000000):
            with self.assertRaises(ValueError):
                sc.execute_contract(HEIGHT, ADDRESS, CALLER, block_height=height)


class BlockHeightRPC(unittest.IsolatedAsyncioTestCase):
    async def test_next_height_and_estimate(self):
        controller = Mock()
        controller.wallet.address = CALLER
        server = rpc.RPCServer(controller)
        with (
            patch.object(chain, "blockchain", [Mock()] * 4),
            patch.object(chain, "AA_ACTIVATION_HEIGHT", 2),
            patch.object(chain, "AA_V2_ACTIVATION_HEIGHT", 5),
            patch.object(db, "read_code", return_value=HEIGHT),
            patch.object(sc, "execute_contract",
                         return_value=sc.CallResult(True, 1, 100, return_data=b"\x01")) as execute,
        ):
            self.assertFalse(await server._dispatch("dochacoin_aaV2Active", []))
            params = [{"to": ADDRESS.hex(), "from": CALLER.hex()}]
            await server._dispatch("dochacoin_call", params)
            self.assertIsNone(execute.call_args.kwargs["block_height"])
            chain.blockchain.append(Mock())
            self.assertTrue(await server._dispatch("dochacoin_aaV2Active", []))
            await server._dispatch("dochacoin_call", params)
            self.assertEqual(execute.call_args.kwargs["block_height"], 5)
            await server._dispatch("dochacoin_estimateGas", params)
            self.assertEqual(execute.call_args.kwargs["block_height"], 5)
