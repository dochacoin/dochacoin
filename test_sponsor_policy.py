# SPDX-License-Identifier: GPL-3.0-or-later
"""Sponsorship reservations, persisted quotas, and concurrent grant requests."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import identity
from aa import UserOperation
from sponsor_policy import Policy, PolicyStore


class SponsorPolicyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.sponsor = identity.Wallet.generate()
        self.entry = b"e" * 20
        self.bundler = b"b" * 20
        self.account = b"a" * 20
        self.store = PolicyStore(self.folder, self.entry.hex())
        self.policy = Policy(True, self.bundler.hex(), (self.account.hex(),), 0,
                             5_000_000, 2_000_000, 1_000_000)
        self.store.save(self.policy)

    def op(self, nonce=0, *, account=None, height=1, fee=1_000_000):
        calldata = b"\x03" + nonce.to_bytes(4, "little") + bytes(101)
        return UserOperation(self.entry, account or self.account, self.bundler,
                             self.sponsor.public_key, calldata, height, height + 9,
                             500_000, fee)

    def issue(self, op, *, automatic=True, height=1, deposit=10_000_000, **kwargs):
        return self.store.issue(op, self.sponsor, automatic=automatic, height=height,
                                deposit=deposit, **kwargs)

    def test_whitelist_restart_and_idempotency(self):
        issued = self.issue(self.op())
        issued.validate()
        self.store = PolicyStore(self.folder, self.entry.hex())
        self.assertEqual(self.store.load(), self.policy)
        retry = self.issue(self.op(height=2), height=2)
        self.assertEqual(issued, retry)
        with self.assertRaisesRegex(ValueError, "validity window"):
            self.issue(replace(self.op(), valid_until=5))
        usage = self.store.usage(self.account.hex(), height=2)
        self.assertEqual(usage["daily_spent"], 1_000_000)
        self.assertEqual(usage["daily_count"], 1)
        self.assertEqual(usage["reserved"], 1_000_000)
        with self.assertRaisesRegex(ValueError, "reserves"):
            self.issue(self.op(fee=900_000), height=2)
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.issue(self.op(account=b"x" * 20))

    def test_daily_and_per_account_budgets(self):
        other = b"x" * 20
        self.store.save(replace(self.policy, whitelist=(other.hex(), self.account.hex()),
                                daily_budget=3_000_000))
        with patch("sponsor_policy._day", return_value="2026-12-20"):
            self.issue(self.op())
            self.issue(self.op(1))
            with self.assertRaisesRegex(ValueError, "account budget"):
                self.issue(self.op(2))
            self.issue(self.op(account=other))
            with self.assertRaisesRegex(ValueError, "Daily sponsorship budget"):
                self.issue(self.op(1, account=other))
        with patch("sponsor_policy._day", return_value="2026-12-21"):
            self.issue(self.op(2))
            usage = self.store.usage(self.account.hex(), height=1)
            self.assertEqual(usage["daily_spent"], 1_000_000)
            self.assertEqual(usage["reserved"], 4_000_000)
            self.assertEqual(usage["lifetime_count"], 3)

    def test_free_first_count_and_nonce(self):
        self.store.save(replace(self.policy, whitelist=(), first_free=2))
        self.issue(self.op())
        self.issue(self.op(1))
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.issue(self.op(0, height=11), height=11)
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.issue(self.op(2, account=b"x" * 20))

    def test_manual_counts_and_reservations(self):
        self.store.save(Policy())
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.issue(self.op())
        self.issue(self.op(), automatic=False)
        with self.assertRaisesRegex(ValueError, "unreserved"):
            self.issue(self.op(1), automatic=False, deposit=1_999_999)
        self.store.save(replace(self.policy, daily_budget=1_000_000))
        with self.assertRaisesRegex(ValueError, "Daily sponsorship budget"):
            self.issue(self.op(1))
        self.assertEqual(self.store.usage(height=11)["reserved"], 0)

    def test_concurrent_distinct_requests_and_duplicates(self):
        self.store.save(replace(self.policy, account_budget=1_000_000))

        def attempt(nonce):
            store = PolicyStore(self.folder, self.entry.hex())
            try:
                return store.issue(self.op(nonce), self.sponsor, automatic=True, height=1,
                                   deposit=10_000_000)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(attempt, range(8)))
            winner = next(op for op in results if op is not None)
            self.assertEqual(sum(op is not None for op in results), 1)
            retries = list(executor.map(attempt, [winner.nonce] * 8))
        self.assertTrue(all(op == winner for op in retries))
        self.assertEqual(self.store.usage()["daily_count"], 1)

    def test_invalid_policy_and_grant(self):
        for policy in (
            replace(self.policy, max_fee=-1), replace(self.policy, daily_budget=0),
            replace(self.policy, bundler="aa"), replace(self.policy, first_free=True),
            replace(self.policy, whitelist=("bad",)),
        ):
            with self.assertRaises(ValueError):
                self.store.save(policy)
        for op in (
            replace(self.op(), bundler=b"x" * 20),
            replace(self.op(), valid_until=31), self.op(fee=1_000_001),
            replace(self.op(), sponsor_key=b"x" * 32),
            replace(self.op(), entry_point=b"z" * 20),
        ):
            with self.assertRaises(ValueError):
                self.issue(op)
        with self.assertRaisesRegex(ValueError, "policy changed"):
            self.issue(self.op(), expected_policy=Policy())
        with self.assertRaisesRegex(ValueError, "current block range"):
            self.issue(self.op(), height=11)
        self.assertEqual(self.store.usage()["daily_count"], 0)
