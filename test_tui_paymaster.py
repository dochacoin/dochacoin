# SPDX-License-Identifier: GPL-3.0-or-later
"""Pilot checks for Paymaster interaction and explicit confirmations."""

import asyncio
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from textual.widgets import Static, TabbedContent

from paymaster_tui import PaymasterPanel
from sponsor_policy import Policy
from test_tui import FakeController
from tui import DochacoinApp


class TestPaymasterTui(unittest.TestCase):
    def test_workflow(self):
        entry = "11" * 20
        bundler = "22" * 20
        account = "33" * 20
        policy = Policy(enabled=True, bundler=bundler, whitelist=(account,),
                        first_free=3, daily_budget=4000000, account_budget=2000000,
                        max_fee=1000000)
        service = Mock()
        service.deploy.return_value = entry
        service.info.return_value = {"active": True, "balance": 1000}
        service.policy.return_value = policy
        service.review.return_value = {"fee": 1000000}
        service.issue.return_value = {"signature": "abc"}
        service.request_sponsorship.return_value = {"signature": "def"}
        service.relay.return_value = "op-hash"
        req = {"account": account, "domain": "44" * 32, "body": "0300000000",
               "approvals": ["aa" * 96], "bundler": bundler,
               "fee": 1000000, "call_gas": 500000, "blocks": 30}

        async def go():
            app = DochacoinApp(FakeController())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("p")
                self.assertEqual(app.query_one(TabbedContent).active, "tab-paymaster")
                panel = app.query_one(PaymasterPanel)
                self.assertFalse(panel.check("enabled").value)

                async def act(name):
                    panel.start("pm-" + name)
                    await app.workers.wait_for_complete()

                await act("deploy")
                self.assertEqual(panel.field("entry").value, entry)
                await act("refresh")
                self.assertIn("1000", str(panel.query_one("#pm-info", Static).render()))
                panel.field("amount").value = "50"
                await act("deposit")
                service.deposit.assert_not_called()
                panel.check("confirm-money").value = True
                await act("deposit")
                service.deposit.assert_called_once_with(entry, 50)
                await act("withdraw")
                service.withdraw.assert_not_called()
                panel.check("confirm-money").value = True
                await act("withdraw")
                service.withdraw.assert_called_once_with(entry, 50)
                await act("load")
                self.assertTrue(panel.check("enabled").value)
                await act("save")
                service.save.assert_not_called()
                panel.check("confirm-policy").value = True
                await act("save")
                service.save.assert_called_once_with(entry, policy)
                panel.text("request").text = json.dumps(req)
                await act("issue")
                service.issue.assert_not_called()
                await act("review")
                panel.check("confirm-issue").value = True
                panel.text("request").text = json.dumps({**req, "fee": 20})
                await act("issue")
                service.issue.assert_not_called()
                panel.text("request").text = json.dumps(req)
                await act("review")
                panel.check("confirm-issue").value = True
                await act("issue")
                service.issue.assert_called_once_with(entry, req, automatic=False)
                await act("auto")
                service.issue.assert_called_with(entry, req, automatic=True)
                await act("remote")
                service.request_sponsorship.assert_called_once_with(
                    entry, req, "http://127.0.0.1:8547"
                )
                service.relay.assert_not_called()
                await act("relay")
                service.relay.assert_called_once_with(
                    {"signature": "def"}, "http://127.0.0.1:8546"
                )

        module = SimpleNamespace(Paymaster=Mock(return_value=service))
        with patch.dict(sys.modules, {"paymaster": module}):
            asyncio.run(go())
