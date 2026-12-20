# SPDX-License-Identifier: GPL-3.0-or-later
"""Textual listener, real wallet signatures, DVM simulation and durable sponsor limits."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

import chain
import db
import identity
import node
import smartcontract
from aa import UserOperation, encode_bundle
from c_sdk.smart_account import batch, transfer
from paymaster import Paymaster
from paymaster_tui import PaymasterPanel
from smart_wallet import SmartWallet
from sponsor_policy import Policy
from test_tui import FakeController
from tui import DochacoinApp


class SponsorWorkflow(unittest.IsolatedAsyncioTestCase):
    async def test_first_free_then_whitelist(self):
        with (
            tempfile.TemporaryDirectory() as sponsor_dir,
            tempfile.TemporaryDirectory() as owner_dir,
        ):
            sponsor = node.NodeController(sponsor_dir, 0, [])
            owner = node.NodeController(owner_dir, 0, [])
            pm = Paymaster(sponsor)
            client = Paymaster(owner)
            wallet = SmartWallet(owner)
            payer = identity.Wallet.generate().address
            codes = {}
            balances = {}

            def deploy(code_hex):
                code = bytes.fromhex(code_hex)
                address = smartcontract.contract_address(code)
                codes[address] = code
                return address.hex()

            def read(key):
                return balances.get(key, 0)

            with (
                patch.object(chain, "blockchain", [chain.Block()]),
                patch.object(chain, "AA_ACTIVATION_HEIGHT", 1),
                patch.object(chain, "AA_V2_ACTIVATION_HEIGHT", 1),
                patch.object(db, "read_code", codes.get),
                patch.object(db, "read_balance", lambda key: read(db.balance_db_key(key))),
                patch.object(db, "read_raw", read),
                patch.object(node.NodeController, "deploy", side_effect=deploy),
            ):
                entry = await asyncio.to_thread(pm.deploy)
                address = await asyncio.to_thread(wallet.create)
                domain = wallet.info(address)["domain"]
                balances[db.balance_db_key(bytes.fromhex(address))] = 10
                balances[db.balance_db_key(bytes.fromhex(entry))] = 3_000_000

                def request(nonce):
                    body = batch(nonce, [transfer(payer, 1)]).hex()
                    return {
                        "account": address,
                        "domain": domain,
                        "body": body,
                        "approvals": [wallet.approve(address, body)],
                        "bundler": payer.hex(),
                        "fee": 1_000_000,
                        "call_gas": 500_000,
                        "blocks": 30,
                    }

                first = request(0)
                policy = Policy(True, payer.hex(), (), 1, 3_000_000, 2_000_000, 1_000_000)
                self.assertFalse(pm.policy(entry).enabled)
                await asyncio.to_thread(pm.save, entry, policy)
                with self.assertRaisesRegex(ValueError, "initial_owner"):
                    await asyncio.to_thread(pm.issue, entry, first, automatic=True)
                app = DochacoinApp(FakeController())
                async with app.run_test(size=(80, 24)):
                    panel = app.query_one(PaymasterPanel)
                    await panel.listen(pm, entry, port=0)
                    url = f"http://127.0.0.1:{panel.runner.addresses[0][1]}"

                    async def send(req):
                        return await asyncio.to_thread(client.request_sponsorship, entry, req, url)

                    with self.assertRaisesRegex(ValueError, "standard Smart Account"):
                        await send(
                            {
                                **first,
                                "initial_owner": owner.wallet.public_key.hex(),
                                "salt": "00" * 32,
                            }
                        )
                    with self.assertRaisesRegex(ValueError, "Bundler"):
                        await send({**first, "bundler": "ff" * 20})
                    grant = await send(first)
                    self.assertEqual(await send(first), grant)
                    self.assertEqual(pm.info(entry, address)["usage"]["daily_count"], 1)
                    with self.assertRaisesRegex(ValueError, "unreserved"):
                        pm.withdraw(entry, 3_000_000)
                    payload = encode_bundle([UserOperation.from_dict(grant)])
                    result = smartcontract.execute_contract(
                        codes[bytes.fromhex(entry)],
                        bytes.fromhex(entry),
                        payer,
                        payload,
                        1_000_000,
                        read,
                        codes.get,
                        native_balances=True,
                        block_height=1,
                    )
                    self.assertTrue(result.success)
                    balances.update(result.writes)
                    second = request(1)
                    with self.assertRaisesRegex(ValueError, "introductory"):
                        await send(second)
                    pm.save(entry, replace(policy, whitelist=(address,)))
                    self.assertEqual(UserOperation.from_dict(await send(second)).nonce, 1)
                    pm.save(entry, replace(policy, enabled=False))
                    with self.assertRaisesRegex(ValueError, "disabled"):
                        await send(second)
                    self.assertEqual(pm.info(entry, address)["usage"]["daily_spent"], 2_000_000)
                self.assertIsNone(panel.runner)
