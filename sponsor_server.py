# SPDX-License-Identifier: GPL-3.0-or-later
"""Local JSON-RPC endpoint for automatic Paymaster sponsorship."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import sqlite3
import time
from collections import deque
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from paymaster import Paymaster

log = logging.getLogger("dochacoin.sponsor")


def _entry_address(value: str) -> str:
    raw = bytes.fromhex(value.removeprefix("0x"))
    if len(raw) != 20:
        raise ValueError("Expected a 20-byte EntryPoint address")
    return raw.hex()


def _dispatch(paymaster: Paymaster, entry_point: str, request: dict) -> dict:
    if not paymaster.policy(entry_point).enabled:
        raise ValueError("Automatic sponsorship is disabled")
    # issue() also checks the live policy while reserving the grant atomically.
    return paymaster.issue(entry_point, request, automatic=True)


def create_app(
    paymaster: Paymaster, entry_point: str, *,
    requests_per_minute: int = 30, concurrent_requests: int = 2,
) -> web.Application:
    entry_point = _entry_address(entry_point)
    if requests_per_minute <= 0 or concurrent_requests <= 0:
        raise ValueError("Request limits must be positive")
    app = web.Application(client_max_size=32 * 1024)
    gate = asyncio.Semaphore(concurrent_requests)
    recent: deque[float] = deque()

    async def handle(request: web.Request) -> web.Response:
        if (
            not request.remote
            or not ipaddress.ip_address(request.remote).is_loopback
            or request.content_type != "application/json"
            or "Origin" in request.headers
        ):
            raise web.HTTPForbidden()
        if gate.locked():
            raise web.HTTPTooManyRequests()
        now = time.monotonic()
        while recent and now - recent[0] >= 60:
            recent.popleft()
        if len(recent) >= requests_per_minute:
            raise web.HTTPTooManyRequests()
        recent.append(now)
        async with gate:
            reply: dict = {"jsonrpc": "2.0", "id": None}
            try:
                payload = await request.json()
                if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
                    raise ValueError("Invalid JSON-RPC request")
                reply["id"] = payload.get("id")
                if payload.get("method") != "docha_sponsorUserOperation":
                    reply["error"] = {"code": -32601, "message": "Method not found"}
                    return web.json_response(reply)
                params = payload.get("params")
                if (
                    not isinstance(params, list) or len(params) != 1
                    or not isinstance(params[0], dict)
                ):
                    raise ValueError("Expected one sponsorship request object")
                reply["result"] = await asyncio.to_thread(
                    _dispatch, paymaster, entry_point, params[0]
                )
            except (ValueError, RecursionError) as exc:
                reply["error"] = {"code": -32000, "message": str(exc)}
            except (RuntimeError, OSError, sqlite3.Error):
                log.exception("Sponsorship request failed")
                reply["error"] = {"code": -32603, "message": "Sponsorship service unavailable"}
            return web.json_response(reply)

    app.router.add_post("/", handle)
    return app


def main() -> None:
    from paymaster import Paymaster
    from smart_rpc import RpcController

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, help="Local sponsor wallet directory")
    parser.add_argument("--entry-point", required=True)
    parser.add_argument("--rpc", default="http://127.0.0.1:8545")
    parser.add_argument("--port", type=int, default=8547)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        entry_point = _entry_address(args.entry_point)
        controller = RpcController(args.data_dir, args.rpc)
        paymaster = Paymaster(controller)
        if not controller.aa_v2_active():
            parser.error("AA v0.2 is not active")
        if not controller.aa_code(entry_point):
            parser.error("EntryPoint deployment is not confirmed")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    log.info("Automatic sponsorship endpoint for %s", entry_point)
    web.run_app(create_app(paymaster, entry_point), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
