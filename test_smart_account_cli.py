# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI argument parsing and live smart account dispatch."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import cli


class SmartAccountCLI(unittest.TestCase):
    def run_account(self, command: list[str], *inputs: str):
        args = cli.parse_wallet_args(
            ["wallet", "account", "--rpc", "http://localhost:9000", *command],
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch("smart_rpc.RpcController") as controller,
            patch("smart_wallet.SmartWallet") as factory,
            patch("builtins.input", side_effect=inputs),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            service = factory.return_value
            controller.return_value.wallet.public_key = bytes(range(32))
            service.create.return_value = "new-address"
            service.send.return_value = "tx-id"
            service.approve.return_value = "signature"
            service.describe.return_value = {"action": "transfer", "amount": 1}
            result = cli.run_wallet_command(args, "test-wallet-dir")
            controller.assert_called_once_with("test-wallet-dir", "http://localhost:9000")
            factory.assert_called_once_with(controller.return_value)
            return result, stdout.getvalue(), stderr.getvalue(), service

    def test_public_key(self):
        result, stdout, _, _ = self.run_account(["public-key"])
        self.assertEqual((result, stdout), (0, bytes(range(32)).hex() + "\n"))

    def test_create_and_send(self):
        result, stdout, _, service = self.run_account(["create"])
        self.assertEqual((result, stdout), (0, "new-address\n"))
        service.create.assert_called_once_with()
        result, stdout, _, service = self.run_account(
            ["send", "wallet", "recipient", "23", "--gas", "400000"],
        )
        self.assertEqual((result, stdout), (0, "tx-id\n"))
        service.send.assert_called_once_with("wallet", "recipient", 23, gas=400000)

    def test_batch_arguments_and_invalid_json(self):
        result, _, _, service = self.run_account(
            ["batch", "wallet", '[{"to":"recipient","amount":4}]'],
        )
        self.assertEqual(result, 0)
        service.batch.assert_called_once_with(
            "wallet", [{"to": "recipient", "amount": 4}], gas=500000,
        )
        result, _, stderr, service = self.run_account(["batch", "wallet", "{}"])
        self.assertEqual(result, 1)
        self.assertIn("JSON array", stderr)
        service.batch.assert_not_called()

    def test_multisig_dispatch(self):
        result, _, _, service = self.run_account(
            ["prepare-rotation", "wallet", "2", "key-1", "key-2"],
        )
        self.assertEqual(result, 0)
        service.prepare_rotation.assert_called_once_with("wallet", 2, ["key-1", "key-2"])
        result, _, _, service = self.run_account(
            ["submit", "wallet", "body", "approval-1", "approval-2"],
        )
        self.assertEqual(result, 0)
        service.submit.assert_called_once_with(
            "wallet", "body", ["approval-1", "approval-2"], gas=500000,
        )

    def test_approval_requires_review(self):
        result, _, stderr, service = self.run_account(["approve", "wallet", "body"], "n")
        self.assertEqual(result, 1)
        self.assertIn("transfer", stderr)
        service.approve.assert_not_called()
        result, stdout, stderr, service = self.run_account(["approve", "wallet", "body"], "y")
        self.assertEqual((result, stdout), (0, "signature\n"))
        self.assertIn("transfer", stderr)
        service.approve.assert_called_once_with("wallet", "body")

    def test_data_directory_options(self):
        for arguments in (
            ["wallet", "--data-dir", "owner-dir", "account", "list"],
            ["wallet", "account", "--data-dir", "owner-dir", "list"],
        ):
            self.assertEqual(cli.parse_wallet_args(arguments).data_dir, "owner-dir")

    def test_main_honors_real_arguments(self):
        import main

        with patch("sys.argv", ["main.py", "wallet", "account", "list"]):
            args = main.parse_args()
        self.assertEqual(args.account_command, "list")
        with patch("sys.argv", ["main.py", "--headless", "--rpc"]):
            args = main.parse_args()
        self.assertTrue(args.headless)
        self.assertTrue(args.rpc)
