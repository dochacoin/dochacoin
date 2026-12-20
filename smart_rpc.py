# SPDX-License-Identifier: GPL-3.0-or-later
"""Local-key controller for Smart Account commands against a running node."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import chain
import identity
import smartcontract


def _address(value: str) -> bytes:
    raw = bytes.fromhex(value.removeprefix("0x").removeprefix("0X"))
    if len(raw) != 20:
        raise ValueError("address must be 20 bytes")
    return raw


class RpcClient:
    """JSON-RPC transport shared by the node and bundler clients."""

    def __init__(self, url: str):
        self.url = urlsplit(url)
        if (
            self.url.scheme not in ("http", "https")
            or not self.url.hostname
            or self.url.username
            or self.url.password
            or self.url.fragment
        ):
            raise ValueError("RPC URL must be an HTTP(S) endpoint")

    def request(self, method: str, params: list[Any]) -> Any:
        connection_type = (
            http.client.HTTPSConnection if self.url.scheme == "https"
            else http.client.HTTPConnection
        )
        hostname = self.url.hostname
        if hostname is None:
            raise ValueError("missing RPC hostname")
        connection = connection_type(hostname, self.url.port, timeout=20)
        path = self.url.path or "/"
        if self.url.query:
            path += "?" + self.url.query
        payload = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
        }).encode()
        try:
            connection.request("POST", path, payload, {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f"RPC HTTP error {response.status}")
            body = response.read(2 * 1024 * 1024 + 1)
            if len(body) > 2 * 1024 * 1024:
                raise ValueError("RPC response too large")
            result = json.loads(body)
        except (OSError, http.client.HTTPException, UnicodeError) as exc:
            raise ValueError(f"RPC request failed: {exc}") from exc
        finally:
            connection.close()
        if not isinstance(result, dict) or result.get("id") != 1:
            raise ValueError("invalid RPC response")
        if "error" in result:
            error = result["error"]
            message = error.get("message") if isinstance(error, dict) else error
            raise ValueError(f"RPC rejected {method}: {message}")
        if "result" not in result:
            raise ValueError("missing RPC result")
        return result["result"]


class RpcController(RpcClient):
    """Sign ordinary v4 transactions locally and submit them to a live node."""

    def __init__(self, data_dir: str, url: str):
        super().__init__(url)
        self.data_dir = data_dir
        wallet_path = Path(data_dir) / "wallet.pem"
        if not wallet_path.is_file():
            raise ValueError(f"wallet not found at {wallet_path}; create it with the node first")
        self.wallet = identity.Wallet.load(str(wallet_path))

    _rpc = RpcClient.request

    def _check_chain(self) -> None:
        if int(self._rpc("dochacoin_chainId", []), 16) != smartcontract.CHAIN_ID:
            raise ValueError("RPC chain ID differs from the local network")

    def aa_active(self) -> bool:
        self._check_chain()
        result = self._rpc("dochacoin_aaActive", [])
        if not isinstance(result, bool):
            raise ValueError("invalid account activation response")
        return result

    def aa_v2_active(self) -> bool:
        self._check_chain()
        return self._rpc("dochacoin_aaV2Active", []) is True

    def native_active(self) -> bool:
        self._check_chain()
        return self._rpc("dochacoin_nativeAAActive", []) is True

    def next_nonce(self, address_hex: str) -> int:
        return int(self._rpc("dochacoin_getTransactionCount", [
            _address(address_hex).hex(), "pending",
        ]), 16)

    def submit_signed(self, tx: chain.Transaction) -> str:
        self._check_chain()
        if not tx.verify():
            raise ValueError("Invalid envelope signature")
        return str(self._rpc("dochacoin_sendRawTransaction", ["0x" + tx.serialize().hex()]))

    def simulate_native(self, tx: chain.Transaction) -> dict:
        self._check_chain()
        return self._rpc("dochacoin_simulateNativeTransaction", ["0x" + tx.serialize().hex()])

    def height(self) -> int:
        return int(self._rpc("dochacoin_blockNumber", []), 16)

    def receipt(self, txid: str) -> dict | None:
        return self._rpc("dochacoin_getTransactionReceipt", [txid])

    def aa_code(self, address_hex: str) -> bytes | None:
        raw = self._rpc("dochacoin_getCode", [_address(address_hex).hex(), "latest"])
        return bytes.fromhex(raw.removeprefix("0x")) or None

    def aa_simulate(self, address_hex: str, calldata: bytes, gas: int,
                    *, caller: bytes | None = None) -> bytes:
        raw = self._rpc("dochacoin_call", [{
            "to": _address(address_hex).hex(),
            "from": (caller or self.wallet.address).hex(),
            "data": "0x" + calldata.hex(),
            "gas": hex(gas),
        }])
        return bytes.fromhex(raw.removeprefix("0x"))

    def estimate(self, address_hex: str, calldata: bytes, gas: int) -> int:
        return int(self._rpc("dochacoin_estimateGas", [{
            "to": _address(address_hex).hex(), "from": self.wallet.address.hex(),
            "data": calldata.hex(), "gas": hex(gas),
        }]), 16)

    def balance(self, address_hex: str) -> int:
        return int(self._rpc("dochacoin_getBalance", [_address(address_hex).hex()]), 16)

    def _submit(self, receiver: bytes, amount: int, *, kind: int = 0,
                data: bytes = b"", gas: int = 0) -> str:
        self._check_chain()
        nonce = int(self._rpc("dochacoin_getTransactionCount", [
            self.wallet.address.hex(), "pending",
        ]), 16)
        tx = chain.Transaction(self.wallet.address, receiver, amount, kind=kind, data=data,
                               gas=gas, nonce=nonce).signed(self.wallet)
        return str(self._rpc("dochacoin_sendRawTransaction", ["0x" + tx.serialize().hex()]))

    def deploy(self, bytecode_hex: str) -> str:
        code = bytes.fromhex(bytecode_hex)
        self._submit(bytes(20), 0, kind=1, data=code)
        return smartcontract.contract_address(code).hex()

    def submit_transfer(self, receiver_hex: str, amount: int) -> str:
        if not 0 < amount < 2**256:
            raise ValueError("amount must be a positive uint256")
        return self._submit(_address(receiver_hex), amount)

    def call(self, address_hex: str, calldata: bytes, gas: int = 500_000) -> str:
        if not 0 < gas <= chain.MAX_TX_GAS:
            raise ValueError("gas must be positive and within the transaction limit")
        return self._submit(_address(address_hex), 0, kind=2, data=calldata, gas=gas)
