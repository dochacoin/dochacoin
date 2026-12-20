# SPDX-License-Identifier: GPL-3.0-or-later
"""Bundler queue, batching, and lifecycle tests with a simulated RPC node."""

import unittest
from unittest.mock import Mock, patch

import aa_pool


class BundlerTests(unittest.TestCase):
    def setUp(self):
        self.entry = b"e" * 20
        self.sponsor = b"s" * 32
        self.payer = b"p" * 20
        self.controller = Mock()
        self.controller.wallet.address = self.payer
        self.controller.height.return_value = 10
        self.controller.aa_v2_active.return_value = True
        self.controller.balance.return_value = 10_000_000
        self.controller.aa_simulate.return_value = (1).to_bytes(8, "big")
        self.controller.call.return_value = "33" * 32
        self.controller.receipt.return_value = None
        self.bundler = aa_pool.Bundler(self.controller, self.entry.hex(), self.sponsor.hex())
        self.codec = patch.object(
            aa_pool, "encode_bundle", side_effect=lambda ops: bytes(op.nonce for op in ops)
        )
        self.codec.start()
        self.addCleanup(self.codec.stop)

    def operation(self, index, account=None, nonce=None):
        op = Mock()
        op.account = account if account is not None else bytes([index]) * 20
        op.nonce = index if nonce is None else nonce
        op.entry_point = self.entry
        op.bundler = self.payer
        op.sponsor_key = self.sponsor
        op.fee = 1_000_000
        op.call_gas = 500_000
        op.valid_after = 1
        op.valid_until = 100
        op.digest.return_value = bytes([index]) * 32
        op.to_dict.return_value = {"nonce": op.nonce}
        return op

    def test_send_dedup_and_nonce_conflict(self):
        op = self.operation(1)
        key = self.bundler.send(op)
        self.assertEqual(key, self.bundler.send(op))
        self.controller.aa_simulate.assert_called_once()
        alternative = self.operation(2, account=op.account, nonce=op.nonce)
        with self.assertRaisesRegex(ValueError, "already reserved"):
            self.bundler.send(alternative)

    def test_validation_rejects_wrong_sponsor_and_height(self):
        op = self.operation(1)
        op.sponsor_key = b"x" * 32
        with self.assertRaisesRegex(ValueError, "Untrusted"):
            self.bundler.send(op)
        op.sponsor_key = self.sponsor
        op.valid_until = 10
        with self.assertRaisesRegex(ValueError, "valid block"):
            self.bundler.send(op)
        op.valid_until = 100
        self.controller.aa_v2_active.return_value = False
        with self.assertRaisesRegex(ValueError, "not active"):
            self.bundler.send(op)
        self.controller.aa_simulate.assert_not_called()

    def test_flush_rechecks_and_skips_invalid_and_conflicting(self):
        keys = [self.bundler.send(self.operation(i)) for i in range(1, 5)]

        def simulate(address, data, gas):
            if data in (b"\x01", b"\x02\x03"):
                return b""
            return (1).to_bytes(8, "big")

        self.controller.aa_simulate.side_effect = simulate
        self.assertEqual(self.bundler.flush(), "33" * 32)
        self.controller.call.assert_called_once_with(self.entry.hex(), b"\x02\x04", 2_000_000)
        self.assertEqual(self.bundler.get(keys[0])["status"], "invalid")
        self.assertEqual(self.bundler.get(keys[2])["status"], "queued")
        self.assertIsNone(self.bundler.flush())
        self.assertIsNone(self.bundler.receipt(keys[1]))

    def test_receipt_and_reorg(self):
        key = self.bundler.send(self.operation(1))
        self.bundler.flush()
        receipt = {"status": "0x1", "blockHash": "44" * 32}
        self.controller.receipt.return_value = receipt
        self.assertTrue(self.bundler.receipt(key)["success"])
        self.controller.receipt.return_value = None
        self.assertIsNone(self.bundler.receipt(key))
        self.assertEqual(self.bundler.get(key)["status"], "reorged")
        self.assertIsNone(self.bundler.flush())
        self.controller.call.assert_called_once()
        self.controller.receipt.return_value = {"status": "0x0"}
        self.assertFalse(self.bundler.receipt(key)["success"])

    def test_uncertain_submission_not_retried(self):
        key = self.bundler.send(self.operation(1))
        self.controller.call.side_effect = ValueError("RPC disconnected")
        with self.assertRaisesRegex(ValueError, "disconnected"):
            self.bundler.flush()
        self.assertEqual(self.bundler.get(key)["status"], "uncertain")
        self.assertIsNone(self.bundler.flush())
        self.controller.call.assert_called_once()

    def test_expiry_and_queue_limit(self):
        with (
            patch.object(aa_pool, "MAX_POOL_OPS", 1),
            patch.object(aa_pool.time, "monotonic", return_value=0) as clock,
        ):
            key = self.bundler.send(self.operation(1))
            with self.assertRaisesRegex(ValueError, "pool is full"):
                self.bundler.send(self.operation(2))
            clock.return_value = aa_pool.POOL_TTL + 1
            self.bundler.send(self.operation(2))
            self.assertEqual(self.bundler.get(key)["status"], "expired")
            self.bundler.flush()
            self.controller.call.assert_called_once_with(self.entry.hex(), b"\x02", 1_000_000)

    def test_bounded_bundle_size(self):
        for index in range(1, 10):
            self.bundler.send(self.operation(index))
        self.bundler.flush()
        self.controller.call.assert_called_once_with(
            self.entry.hex(), bytes(range(1, 9)), 8_000_000
        )
