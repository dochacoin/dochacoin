# SPDX-License-Identifier: GPL-3.0-or-later
"""Smart account operations shared by the local TUI and live RPC client."""

import json
import secrets
from pathlib import Path

import chain
import smartcontract
from c_sdk import smart_account as sdk


def _hex(value: str, size: int | None = None) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Expected hex string")
    data = bytes.fromhex(value.removeprefix("0x"))
    if size is not None and len(data) != size:
        raise ValueError(f"Expected {size} bytes in hex")
    return data


def _positive(value: int) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("Expected a positive integer")
    return value


def _action(action: dict) -> bytes:
    if isinstance(action, dict):
        if set(action) == {"to", "amount"}:
            return sdk.transfer(_hex(action["to"], 20), _positive(action["amount"]))
        if set(action) == {"to", "gas", "data"}:
            return sdk.call(_hex(action["to"], 20), _positive(action["gas"]), _hex(action["data"]))
    raise ValueError("Each action needs to + amount or to + gas + data")


class SmartWallet:
    def __init__(self, controller):
        self.node = controller
        self.root = Path(controller.data_dir) / "smart_accounts"

    def status(self) -> tuple[bool, str]:
        return self.node.aa_active(), self.node.wallet.public_key.hex()

    def addresses(self) -> list[str]:
        return sorted(p.stem for p in self.root.glob("*.json") if len(p.stem) == 40)

    def _save(self, account: sdk.Account, **metadata: str) -> None:
        self.root.mkdir(exist_ok=True)
        path = self.root / (account.address.hex() + ".json")
        with path.open("x", encoding="utf-8") as stream:
            json.dump(dict(domain=account.domain.hex(), **metadata), stream)

    def _account(self, address: str) -> sdk.Account:
        key = _hex(address, 20)
        path = self.root / (key.hex() + ".json")
        if not path.is_file():
            raise ValueError("Unknown account. Import its address and domain first.")
        metadata = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or "domain" not in metadata:
            raise ValueError("Invalid account metadata")
        return sdk.Account(key, _hex(metadata["domain"], 32))

    def _active(self) -> None:
        if not self.node.aa_active():
            raise ValueError("Smart accounts are not active on this network")

    def create(self) -> str:
        self._active()
        salt = secrets.token_bytes(32)
        owner = self.node.wallet.public_key
        account, code = sdk.build_account(owner, salt)
        # Save before broadcasting so even a lost RPC response is recoverable.
        self._save(account, salt=salt.hex(), initial_owner=owner.hex(), code=code.hex())
        return self.node.deploy(code.hex())

    def import_account(self, address: str, domain_hex: str) -> None:
        account = sdk.Account(_hex(address, 20), _hex(domain_hex, 32))
        if not self._deployed(account):
            raise ValueError("Deployment not confirmed")
        self._query(account, 0)
        self._save(account)

    def _deployed(self, account: sdk.Account) -> bool:
        code = self.node.aa_code(account.address.hex())
        if not code:
            return False
        if smartcontract.contract_address(code) != account.address:
            raise ValueError("Contract code does not match account address")
        return True

    def _query(self, account: sdk.Account, method: int) -> int:
        result = self.node.aa_simulate(account.address.hex(), bytes([method]), 500_000)
        if len(result) != 8:
            raise ValueError("Smart account query failed")
        return int.from_bytes(result, "big")

    def info(self, address: str) -> dict:
        account = self._account(address)
        key = account.address.hex()
        deployed = self._deployed(account)
        return {
            "address": key,
            "domain": account.domain.hex(),
            "active": self.node.aa_active(),
            "deployed": deployed,
            "balance": self.node.balance(key),
            "nonce": self._query(account, 0) if deployed else None,
            "threshold": self._query(account, 1) if deployed else None,
            "owners": self._query(account, 2) if deployed else None,
            "signer": self.node.wallet.public_key.hex(),
        }

    def _ready(self, address: str) -> sdk.Account:
        self._active()
        account = self._account(address)
        if not self._deployed(account):
            raise ValueError("Wait for deployment confirmation")
        return account

    def fund(self, address: str, amount: int) -> str:
        if _positive(amount) >= 2**256:
            raise ValueError("Amount exceeds uint256")
        account = self._ready(address)
        return self.node.submit_transfer(account.address.hex(), amount)

    def prepare(self, address: str, actions: list[dict]) -> str:
        if not isinstance(actions, list):
            raise ValueError("Expected a JSON array of actions")
        nonce = self._query(self._ready(address), 0)
        return sdk.batch(nonce, [_action(a) for a in actions]).hex()

    def prepare_rotation(self, address: str, threshold: int, owners: list[str]) -> str:
        nonce = self._query(self._ready(address), 0)
        return sdk.rotate(nonce, _positive(threshold), [_hex(k, 32) for k in owners]).hex()

    @staticmethod
    def describe(body_hex: str) -> dict:
        """Decode the entire signed body for review. Reject trailing or truncated bytes."""
        body = _hex(body_hex)
        offset = 0

        def take(size: int) -> bytes:
            nonlocal offset
            data = body[offset : offset + size]
            if len(data) != size:
                raise ValueError("Truncated operation")
            offset += size
            return data

        def number(size: int) -> int:
            return int.from_bytes(take(size), "little")

        method, nonce = number(1), number(4)
        if method == 4:
            threshold = number(1)
            keys = [take(32) for _ in range(number(1))]
            sdk.rotate(nonce, threshold, keys)
            result = {"nonce": nonce, "threshold": threshold, "owners": [k.hex() for k in keys]}
        elif method == 3:
            actions = []
            for _ in range(number(1)):
                kind, target = number(1), take(20).hex()
                if kind == 0:
                    actions.append({"to": target, "amount": number(32)})
                elif kind == 1:
                    actions.append({"to": target, "gas": number(4), "data": take(number(4)).hex()})
                else:
                    raise ValueError("Unknown action")
            sdk.batch(nonce, [_action(a) for a in actions])
            result = {"nonce": nonce, "actions": actions}
        else:
            raise ValueError("Unknown operation")
        if offset != len(body):
            raise ValueError("Unexpected trailing bytes")
        return result

    def approve(self, address: str, body_hex: str) -> str:
        account = self._ready(address)
        if self.describe(body_hex)["nonce"] != self._query(account, 0):
            raise ValueError("Stale or incorrect account nonce")
        return account.approve(_hex(body_hex), self.node.wallet).hex()

    def submit(self, address: str, body_hex: str, approvals: list[str], gas: int = 500_000) -> str:
        account = self._ready(address)
        if _positive(gas) > chain.MAX_TX_GAS:
            raise ValueError("Gas exceeds transaction limit")
        if self.describe(body_hex)["nonce"] != self._query(account, 0):
            raise ValueError("Stale or incorrect account nonce")
        if len(approvals) != self._query(account, 1):
            raise ValueError("Wrong signature count. Use prepare, approve and submit for multisig.")
        data = account.encode(_hex(body_hex), [_hex(a, 96) for a in approvals])
        key = account.address.hex()
        if self.node.aa_simulate(key, data, gas) != (1).to_bytes(8, "big"):
            raise ValueError("Simulation failed. Check owners, balance, calls and gas limit.")
        return self.node.call(key, data, gas)

    def batch(self, address: str, actions: list[dict], gas: int = 500_000) -> str:
        body = self.prepare(address, actions)
        return self.submit(address, body, [self.approve(address, body)], gas)

    def send(self, address: str, recipient: str, amount: int, gas: int = 500_000) -> str:
        return self.batch(address, [{"to": recipient, "amount": amount}], gas)

    def rotate(self, address: str, threshold: int, owners: list[str], gas: int = 500_000) -> str:
        body = self.prepare_rotation(address, threshold, owners)
        return self.submit(address, body, [self.approve(address, body)], gas)
