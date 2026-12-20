# SPDX-License-Identifier: GPL-3.0-or-later
"""Native account action and CLI signing tests."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest.mock import patch

import chain
import cli
import identity
import native_account as aa
import native_cli
import smartcontract


class NativeSdkTest(unittest.TestCase):
    def setUp(self):
        self.owner = identity.Wallet.generate()
        self.payer = identity.Wallet.generate()
        self.account = bytes(range(20))

    def test_actions(self):
        pubkey = self.owner.public_key
        actions = (
            aa.transfer(self.payer.address, 1),
            aa.call(self.payer.address, 1000, b"abc"),
            aa.rotate(pubkey),
            aa.session(pubkey, self.payer.address, b"abcd", 10, 1000),
            aa.revoke(), aa.guardians(1, [pubkey]), aa.guardians(0, []),
            aa.recover(pubkey),
        )
        for action in actions:
            decoded = aa.describe_action(action)
            self.assertEqual(native_cli._action(decoded), action)
        with self.assertRaises(ValueError):
            aa.guardians(1, [pubkey, pubkey])
        with self.assertRaises(ValueError):
            aa.describe_action(aa.revoke() + b"\x00")

    def test_signature_and_payer(self):
        tx = aa.unsigned(self.account, self.payer.address, 0,
                         aa.transfer(self.payer.address, 1))
        proof = aa.approve(tx, self.owner)
        self.assertTrue(identity.verify(proof[:32], chain.native_digest(tx), proof[32:]))
        signed = aa.finalize(tx, [proof], self.payer)
        self.assertEqual(signed.additional_info, proof)
        self.assertEqual(signed.pubkey, self.payer.public_key)
        self.assertTrue(signed.verify())
        with self.assertRaises(ValueError):
            aa.finalize(tx, [proof], self.owner)
        with self.assertRaises(ValueError):
            aa.finalize(replace(tx, nonce=1), [proof], self.payer)
        with self.assertRaises(ValueError):
            aa.finalize(tx, [proof, proof], self.payer)

    def test_compiled_account_marker_and_salt(self):
        address, code = aa.build_account(self.owner.public_key, bytes(32))
        self.assertTrue(code.endswith(bytes(32) + chain.NATIVE_ACCOUNT_MARKER))
        self.assertEqual(address, smartcontract.contract_address(code))
        self.assertEqual(len(code) % 4, 0)

    def test_cli_dispatch_and_confirmation(self):
        tx = aa.unsigned(self.account, self.payer.address, 0, aa.revoke())
        raw = json.dumps(tx.to_dict())
        args = cli.parse_wallet_args(["wallet", "native", "approve", raw])
        with patch("native_cli.RpcController") as rpc:
            rpc.return_value.native_active.return_value = True
            rpc.return_value.wallet = self.owner
            with patch("builtins.input", return_value="n"), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.run_wallet_command(args, "."), 1)
            output = io.StringIO()
            with (patch("builtins.input", return_value="y"), redirect_stderr(io.StringIO()),
                  redirect_stdout(output)):
                self.assertEqual(cli.run_wallet_command(args, "."), 0)
            self.assertEqual(output.getvalue().strip(), aa.approve(tx, self.owner).hex())
        with self.assertRaises(ValueError):
            native_cli._transaction(json.dumps(replace(tx, amount=1).to_dict()))

    def test_fund_requires_confirmed_native_deployment(self):
        args = cli.parse_wallet_args(["wallet", "native", "fund", self.account.hex(), "100"])
        with patch("native_cli.RpcController") as rpc:
            client = rpc.return_value
            client.native_active.return_value = True
            client.aa_code.return_value = b"ordinary contract code"
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.run_wallet_command(args, "."), 1)
            client.submit_transfer.assert_not_called()
            code = b"test" + chain.NATIVE_ACCOUNT_MARKER
            address = smartcontract.contract_address(code).hex()
            client.aa_code.return_value = code
            client.submit_transfer.return_value = "txid"
            args.account = address
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.run_wallet_command(args, "."), 0)
            client.submit_transfer.assert_called_once_with(address, 100)
