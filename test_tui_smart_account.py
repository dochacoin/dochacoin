# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from textual.widgets import Checkbox, Input, Static, TabbedContent, TextArea

import tui
from test_tui import FakeController


class TestSmartAccountTui(unittest.TestCase):
    def test_wallet_workflow(self):
        address = "11" * 20
        recipient = "22" * 20
        owner = "33" * 32
        service = Mock()
        service.status.return_value = (False, owner)
        service.addresses.return_value = []
        service.info.return_value = {"address": address, "balance": 100, "nonce": 0}
        service.create.return_value = address
        service.approve.return_value = "44" * 96
        service.describe.return_value = {"method": "batch", "nonce": 0}
        service.prepare.return_value = "0300000000"
        service.prepare_rotation.return_value = "0400000000"
        for name in ("fund", "send", "rotate", "batch", "submit"):
            getattr(service, name).return_value = "55" * 32

        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("a")
                await app.workers.wait_for_complete()
                self.assertEqual(app.query_one(TabbedContent).active, "tab-smart")
                self.assertIn(owner, str(app.query_one("#smart-network", Static).render()))

                async def act(name):
                    app._start_smart_action(f"smart-{name}")
                    await app.workers.wait_for_complete()

                def field(name, value):
                    app.query_one(f"#smart-{name}", Input).value = value

                await act("create")
                service.create.assert_called_once()
                self.assertEqual(app.query_one("#smart-address", Input).value, address)
                self.assertIn("100", str(app.query_one("#smart-info", Static).render()))

                field("fund-amount", "1000")
                await act("fund")
                service.fund.assert_called_once_with(address, 1000)
                field("recipient", recipient)
                field("amount", "5")
                await act("send")
                service.send.assert_called_once_with(address, recipient, 5, 500000)

                field("threshold", "1")
                field("owners", owner)
                await act("rotate")
                service.rotate.assert_not_called()
                app.query_one("#smart-confirm-rotate", Checkbox).value = True
                await act("rotate")
                service.rotate.assert_called_once_with(address, 1, [owner], 500000)

                app.query_one("#smart-actions", TextArea).text = json.dumps(
                    [{"to": recipient, "amount": 5}]
                )
                await act("batch")
                service.batch.assert_called_once_with(
                    address, [{"to": recipient, "amount": 5}], 500000
                )
                await act("prepare-rotation")
                service.prepare_rotation.assert_called_once_with(address, 1, [owner])
                self.assertEqual(app.query_one("#smart-body", TextArea).text, "0400000000")
                await act("prepare")
                service.prepare.assert_called_once_with(address, [{"to": recipient, "amount": 5}])
                self.assertEqual(app.query_one("#smart-body", TextArea).text, "0300000000")
                await act("approve")
                service.approve.assert_not_called()
                await act("describe")
                app.query_one("#smart-confirm-body", Checkbox).value = True
                await act("approve")
                service.approve.assert_called_once_with(address, "0300000000")
                await act("submit")
                service.submit.assert_called_once_with(
                    address, "0300000000", ["44" * 96], 500000
                )
                self.assertIn("55" * 32,
                              str(app.query_one("#smart-result", Static).render()))
                field("domain", "66" * 32)
                await act("import")
                service.import_account.assert_called_once_with(address, "66" * 32)

        mock_module = SimpleNamespace(SmartWallet=Mock(return_value=service))
        with patch.dict(sys.modules, {"smart_wallet": mock_module}):
            asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
