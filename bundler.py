# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback-only AA v0.2 JSON-RPC service with a dedicated transaction payer."""

import argparse
import asyncio
import contextlib
import logging

from aiohttp import web

from aa import UserOperation, encode_bundle
from aa_pool import Bundler
from smart_rpc import RpcController

log = logging.getLogger("dochacoin.bundler")


def dispatch(pool: Bundler, method: str, params: list):
    if method == "docha_supportedEntryPoints" and not params:
        return [pool.entry_point.hex()]
    if method == "docha_bundlerAddress" and not params:
        return pool.controller.wallet.address.hex()
    if len(params) != 1:
        raise ValueError("Expected one parameter")
    arg = params[0]
    if method in ("docha_getUserOperationByHash", "docha_getUserOperationReceipt"):
        if not isinstance(arg, str):
            raise ValueError("Expected operation hash")
        return pool.get(arg) if method.endswith("ByHash") else pool.receipt(arg)
    if method not in ("docha_simulateUserOperation", "docha_sendUserOperation",
                      "docha_estimateUserOperationGas"):
        raise ValueError("Unknown bundler method")
    op = UserOperation.from_dict(arg)
    if method == "docha_sendUserOperation":
        return pool.send(op)
    result = pool.simulate(op)
    if method == "docha_estimateUserOperationGas":
        result["estimatedGas"] = pool.controller.estimate(
            pool.entry_point.hex(), encode_bundle([op]), op.fee
        )
    return result


def create_app(pool: Bundler, interval: float = 2.0) -> web.Application:
    app = web.Application(client_max_size=32 * 1024)
    gate = asyncio.Semaphore(8)

    async def handle(request: web.Request) -> web.Response:
        if request.content_type != "application/json" or request.headers.get("Origin"):
            raise web.HTTPForbidden()
        if gate.locked():
            raise web.HTTPTooManyRequests()
        async with gate:
            reply: dict = {"jsonrpc": "2.0", "id": None}
            try:
                data = await request.json()
                if (not isinstance(data, dict) or data.get("jsonrpc") != "2.0"
                        or not isinstance(data.get("method"), str)
                        or not isinstance(data.get("params", []), list)):
                    raise ValueError("Invalid JSON-RPC request")
                reply["id"] = data.get("id")
                reply["result"] = await asyncio.to_thread(
                    dispatch, pool, data["method"], data.get("params", [])
                )
            except (ValueError, RecursionError) as exc:
                reply["error"] = {"code": -32000, "message": str(exc)}
            return web.json_response(reply)

    async def pump():
        while True:
            await asyncio.sleep(interval)
            try:
                txid = await asyncio.to_thread(pool.flush)
                if txid:
                    log.info("Bundle submitted %s", txid)
            except (ValueError, OSError) as exc:
                log.warning("Bundle processing failed: %s", exc)

    async def lifecycle(_app):
        task = asyncio.create_task(pump())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app.router.add_post("/", handle)
    app.cleanup_ctx.append(lifecycle)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, help="Dedicated funded bundler wallet")
    parser.add_argument("--entry-point", required=True)
    parser.add_argument("--sponsor-key", required=True, help="Sponsor public key in hex")
    parser.add_argument("--rpc", default="http://127.0.0.1:8545")
    parser.add_argument("--port", type=int, default=8546)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        controller = RpcController(args.data_dir, args.rpc)
        pool = Bundler(controller, args.entry_point, args.sponsor_key)
        if not controller.aa_v2_active():
            parser.error("AA v0.2 is not active")
        if not controller.aa_code(pool.entry_point.hex()):
            parser.error("EntryPoint deployment is not confirmed")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    log.info("Bundler address %s", controller.wallet.address.hex())
    web.run_app(create_app(pool), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
