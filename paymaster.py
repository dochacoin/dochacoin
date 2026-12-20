# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared sponsorship path for Textual, CLI and loopback RPC."""

import json
from functools import lru_cache
from pathlib import Path

from aa import UserOperation, build_paymaster, withdraw
from c_sdk.smart_account import Account, build_account
from smart_rpc import RpcClient
from smart_wallet import SmartWallet
from sponsor_policy import Policy, PolicyStore

_paymaster_code = lru_cache(maxsize=8)(build_paymaster)
_account_code = lru_cache(maxsize=64)(build_account)
_SUCCESS = (1).to_bytes(8, "big")
_REQUIRED = {"account", "domain", "body", "approvals", "bundler", "fee", "call_gas", "blocks"}


def _hex(value: str, size: int | None = None) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Expected hexadecimal text")
    result = bytes.fromhex(value.removeprefix("0x"))
    if size is not None and len(result) != size:
        raise ValueError(f"Expected {size} bytes")
    return result


def _payload(request: dict) -> tuple[Account, bytes]:
    if (
        not isinstance(request, dict)
        or not request.keys() >= _REQUIRED
        or (request.keys() - _REQUIRED - {"initial_owner", "salt"})
    ):
        raise ValueError("Invalid sponsorship request fields")
    if type(request["blocks"]) is not int or not 1 <= request["blocks"] < 2**32:
        raise ValueError("Invalid grant lifetime")
    if not isinstance(request["approvals"], list) or not 1 <= len(request["approvals"]) <= 10:
        raise ValueError("Expected 1 to 10 approvals")
    account = Account(_hex(request["account"], 20), _hex(request["domain"], 32))
    body = _hex(request["body"])
    SmartWallet.describe(request["body"])
    return account, account.encode(body, [_hex(a, 96) for a in request["approvals"]])


class Paymaster:
    def __init__(self, controller):
        self.node = controller

    def _store(self, entry: str) -> PolicyStore:
        return PolicyStore(self.node.data_dir, entry)

    def _active(self) -> None:
        if not self.node.aa_v2_active():
            raise ValueError("AA v0.2 is not active")

    def _confirmed(self, entry: str) -> str:
        self._active()
        key = _hex(entry, 20)
        address, code = _paymaster_code(self.node.wallet.public_key)
        if key != address or self.node.aa_code(key.hex()) != code:
            raise ValueError("Expected confirmed Paymaster built for this key and toolchain")
        return key.hex()

    def deploy(self) -> str:
        self._active()
        _, code = _paymaster_code(self.node.wallet.public_key)
        return self.node.deploy(code.hex())

    def info(self, entry: str, account: str = "") -> dict:
        key = _hex(entry, 20).hex()
        return {
            "entry_point": key,
            "sponsor_key": self.node.wallet.public_key.hex(),
            "balance": self.node.balance(key),
            "deployed": bool(self.node.aa_code(key)),
            "active": self.node.aa_v2_active(),
            "usage": self._store(key).usage(account, height=self.node.height() + 1),
        }

    def policy(self, entry: str) -> Policy:
        return self._store(entry).load()

    def save(self, entry: str, policy: Policy) -> None:
        policy = policy.validated()
        if policy.enabled:
            self._confirmed(entry)
        self._store(entry).save(policy)

    def deposit(self, entry: str, amount: int) -> str:
        if type(amount) is not int or not 0 < amount < 2**256:
            raise ValueError("Expected a positive uint256 deposit")
        return self.node.submit_transfer(self._confirmed(entry), amount)

    def withdraw(self, entry: str, amount: int) -> str:
        key = self._confirmed(entry)
        data = withdraw(amount)
        reserved = self._store(key).usage(height=self.node.height() + 1)["reserved"]
        if self.node.balance(key) < amount + reserved:
            raise ValueError("Insufficient unreserved deposit")
        if self.node.aa_simulate(key, data, 200_000) != _SUCCESS:
            raise ValueError("Withdrawal simulation failed")
        return self.node.call(key, data, 200_000)

    def _proof(self, request: dict) -> dict:
        result = dict(request)
        address = _hex(request["account"], 20).hex()
        path = Path(self.node.data_dir) / "smart_accounts" / (address + ".json")
        if not result.get("initial_owner") and not result.get("salt") and path.is_file():
            metadata = json.loads(path.read_text(encoding="utf-8"))
            for name in ("initial_owner", "salt"):
                if name in metadata:
                    result[name] = metadata[name]
        return result

    def _verify_new_account(self, account: Account, request: dict) -> None:
        proof = self._proof(request)
        if not proof.get("initial_owner") or not proof.get("salt"):
            raise ValueError("First-free sponsorship requires initial_owner and salt")
        owner = _hex(proof["initial_owner"], 32)
        salt = _hex(proof["salt"], 32)
        expected, code = _account_code(owner, salt)
        if expected != account or self.node.aa_code(account.address.hex()) != code:
            raise ValueError("Account does not match the standard Smart Account deployment")

    def _prepare(self, entry: str, request: dict, policy: Policy | None) -> UserOperation:
        account, calldata = _payload(request)
        bundler = _hex(request["bundler"], 20)
        if policy is not None:
            if not policy.enabled or bundler.hex() != policy.bundler:
                raise ValueError("Automatic sponsorship disabled or unauthorized Bundler")
            if request["blocks"] > 30:
                raise ValueError("Automatic grants are limited to 30 blocks")
            if type(request["fee"]) is not int or request["fee"] > policy.max_fee:
                raise ValueError("Fee exceeds policy maximum")
            if account.address.hex() not in policy.whitelist:
                if int.from_bytes(calldata[1:5], "little") >= policy.first_free:
                    raise ValueError("Account is outside the whitelist and introductory allowance")
                self._verify_new_account(account, request)
        key = self._confirmed(entry)
        height = self.node.height() + 1
        op = UserOperation(
            bytes.fromhex(key),
            account.address,
            bundler,
            self.node.wallet.public_key,
            calldata,
            height,
            height + request["blocks"] - 1,
            request["call_gas"],
            request["fee"],
        )
        op.unsigned()
        if self.node.balance(key) < op.fee:
            raise ValueError("Insufficient sponsor deposit")
        result = self.node.aa_simulate(
            account.address.hex(), calldata, op.call_gas, caller=op.entry_point
        )
        if result != _SUCCESS:
            raise ValueError("Wallet simulation failed")
        return op

    def review(self, entry: str, request: dict) -> dict:
        op = self._prepare(entry, request, None)
        review = op.to_dict()
        for field in ("signature", "calldata", "valid_after", "valid_until"):
            review.pop(field)
        review["blocks"] = request["blocks"]
        review["operation"] = SmartWallet.describe(request["body"])
        return review

    def issue(self, entry: str, request: dict, *, automatic: bool) -> dict:
        store = self._store(entry)
        policy = store.load() if automatic else None
        op = self._prepare(entry, request, policy)
        signed = store.issue(
            op,
            self.node.wallet,
            automatic=automatic,
            height=self.node.height() + 1,
            deposit=self.node.balance(op.entry_point.hex()),
            expected_policy=policy,
        )
        return signed.to_dict()

    def request_sponsorship(self, entry: str, request: dict, url: str) -> dict:
        account, calldata = _payload(request)
        key = _hex(entry, 20)
        bundler = _hex(request["bundler"], 20)
        result = RpcClient(url).request("docha_sponsorUserOperation", [self._proof(request)])
        op = UserOperation.from_dict(result)
        if (
            op.entry_point != key
            or op.account != account.address
            or op.bundler != bundler
            or op.calldata != calldata
            or op.fee != request["fee"]
            or op.call_gas != request["call_gas"]
            or op.valid_until - op.valid_after + 1 > request["blocks"]
        ):
            raise ValueError("Sponsorship response does not match request")
        return op.to_dict()

    @staticmethod
    def relay(signed: dict, url: str) -> str:
        op = UserOperation.from_dict(signed)
        result = RpcClient(url).request("docha_sendUserOperation", [op.to_dict()])
        if result != op.digest().hex():
            raise ValueError("Bundler returned an unexpected operation hash")
        return result
