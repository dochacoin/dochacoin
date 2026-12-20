# SPDX-License-Identifier: GPL-3.0-or-later
"""Pilot checks for Native AA signing and scanner display."""

import asyncio
import json
import unittest

from textual.widgets import DataTable, Static, TabbedContent

import chain
import identity
import native_account as aa
import smartcontract
from native_tui import NativeAccountPanel
from test_tui import FakeController
from tui import DochacoinApp


class Controller(FakeController):
    def __init__(self):
        super().__init__()
        self.wallet = identity.Wallet.generate()
        self.code = bytes(32) + chain.NATIVE_ACCOUNT_MARKER
        self.account = smartcontract.contract_address(self.code)
        self.submissions = []

    def native_active(self):
        return True

    def aa_code(self, address):
        return self.code if address == self.account.hex() else None

    def next_nonce(self, address):
        return 1

    def submit_signed(self, tx):
        self.submissions.append(tx)
        return tx.hash().hex()

    def recent_transactions(self):
        return [{"hash": "ab" * 32, "sender": self.account.hex(),
                 "receiver": self.wallet.address.hex(), "amount": 0, "kind": 3,
                 "height": 1, "nonce": 0, "status": 0, "fee": 2}]


class TestNativeTui(unittest.TestCase):
    def test_review_and_submission(self):
        async def go():
            controller = Controller()
            app = DochacoinApp(controller)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("n")
                self.assertEqual(app.query_one(TabbedContent).active, "tab-native")
                panel = app.query_one(NativeAccountPanel)

                async def act(name):
                    panel.start("native-" + name)
                    await app.workers.wait_for_complete()

                panel.field("account").value = controller.account.hex()
                panel.field("payer").value = controller.wallet.address.hex()
                await act("prepare")
                raw = panel.text("transaction").text
                tx = chain.Transaction.from_dict(json.loads(raw))
                await act("approve")
                self.assertFalse(panel.text("approvals").text)
                await act("review")
                self.assertIn(controller.wallet.address.hex(),
                              str(panel.query_one("#native-preview", Static).render()))
                panel.check("confirm").value = True
                panel.text("transaction").text = json.dumps(dict(tx.to_dict(), nonce=2))
                await act("approve")
                self.assertFalse(panel.text("approvals").text)
                panel.text("transaction").text = raw
                await act("review")
                panel.check("confirm").value = True
                await act("approve")
                self.assertEqual(panel.text("approvals").text,
                                 aa.approve(tx, controller.wallet).hex())
                await act("submit")
                self.assertFalse(controller.submissions)
                panel.check("confirm").value = True
                await act("submit")
                self.assertEqual(len(controller.submissions), 1)
                self.assertTrue(controller.submissions[0].verify())

        asyncio.run(go())

    def test_native_scanner(self):
        async def go():
            controller = Controller()
            app = DochacoinApp(controller)
            async with app.run_test() as pilot:
                await pilot.press("s")
                await app.workers.wait_for_complete()
                self.assertEqual(app.query_one("#scan-table", DataTable).get_row_at(0)[2],
                                 "Native AA")
                self.assertIn("Плательщик комиссии",
                              str(app.query_one("#scan-details", Static).render()))
        asyncio.run(go())
