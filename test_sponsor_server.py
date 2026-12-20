# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTP checks for the automatic sponsorship service."""

import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from aiohttp.test_utils import TestClient, TestServer

from sponsor_server import create_app


class SponsorServerTest(unittest.IsolatedAsyncioTestCase):
    ENTRY_POINT = "11" * 20

    async def asyncSetUp(self):
        self.paymaster = Mock()
        self.paymaster.policy.return_value = SimpleNamespace(enabled=True)
        self.paymaster.issue.return_value = {"signature": "22" * 64}

    async def _client(self, **kwargs):
        client = TestClient(TestServer(create_app(self.paymaster, self.ENTRY_POINT, **kwargs)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def _post(self, client, params=None, *, method="docha_sponsorUserOperation", **kwargs):
        if params is None:
            params = [{"account": "33" * 20}]
        return await client.post("/", json={
            "jsonrpc": "2.0", "id": 3, "method": method, "params": params,
        }, **kwargs)

    async def test_only_automatic_signing_and_live_policy(self):
        client = await self._client()
        request = {"account": "44" * 20}
        response = await self._post(client, [request])
        self.assertEqual(await response.json(), {
            "jsonrpc": "2.0", "id": 3, "result": self.paymaster.issue.return_value,
        })
        self.paymaster.issue.assert_called_once_with(self.ENTRY_POINT, request, automatic=True)
        self.paymaster.policy.return_value.enabled = False
        reply = await (await self._post(client, [request])).json()
        self.assertIn("disabled", reply["error"]["message"])
        self.paymaster.issue.assert_called_once()

    async def test_method_parameters_origin_and_content_type(self):
        client = await self._client()
        for method, params in (
            ("wallet_sign", [{}]),
            ("docha_sponsorUserOperation", ["abc"]),
            ("docha_sponsorUserOperation", [{}, {}]),
            ("docha_sponsorUserOperation", []),
        ):
            self.assertIn("error", await (await self._post(client, params, method=method)).json())
        response = await self._post(client, headers={"Origin": "https://example.com"})
        self.assertEqual(response.status, 403)
        self.assertEqual((await client.post("/", data="{}")).status, 403)
        too_big = await self._post(client, [{"body": "x" * (33 * 1024)}])
        self.assertEqual(too_big.status, 413)
        self.paymaster.issue.assert_not_called()

    async def test_rate_limit(self):
        client = await self._client(requests_per_minute=1)
        self.assertEqual((await self._post(client)).status, 200)
        self.assertEqual((await self._post(client)).status, 429)
        self.paymaster.issue.assert_called_once()

    async def test_concurrent_request_limit_and_off_loop_execution(self):
        client = await self._client(concurrent_requests=1)
        start = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        thread_ids = []

        def sign(*_args, **_kwargs):
            thread_ids.append(threading.get_ident())
            loop.call_soon_threadsafe(start.set)
            if not release.wait(3):
                raise RuntimeError("Test worker timed out")
            return {"signature": "22" * 64}

        self.paymaster.issue.side_effect = sign
        first = asyncio.create_task(self._post(client))
        try:
            await asyncio.wait_for(start.wait(), timeout=2)
            self.assertEqual((await self._post(client)).status, 429)
        finally:
            release.set()
            self.assertEqual((await first).status, 200)
        self.assertNotEqual(thread_ids, [loop_thread])
        self.paymaster.issue.assert_called_once()

    async def test_policy_denial(self):
        client = await self._client()
        self.paymaster.issue.side_effect = ValueError("Daily sponsorship limit reached")
        response = await self._post(client)
        self.assertEqual(response.status, 200)
        self.assertIn("Daily sponsorship limit", (await response.json())["error"]["message"])


if __name__ == "__main__":
    unittest.main()
