# SPDX-License-Identifier: GPL-3.0-or-later
"""Build native DVM accounts and prepare independently authorized transactions."""

from collections.abc import Sequence
from dataclasses import replace

import chain
import identity
import smartcontract
from c_sdk.build import SDK_ROOT
from c_sdk.smart_account import compile_address


def _fixed(value: bytes, length: int) -> bytes:
    if not isinstance(value, bytes) or len(value) != length:
        raise ValueError(f"Expected {length} bytes")
    return value


def _key(value: bytes) -> bytes:
    if not any(_fixed(value, 32)):
        raise ValueError("Zero public key")
    return value


def _uint(value: int, length: int) -> bytes:
    if type(value) is not int or not 0 <= value < 1 << (length * 8):
        raise ValueError(f"Expected uint{length * 8}")
    return value.to_bytes(length, "little")


def build_account(owner: bytes, salt: bytes) -> tuple[bytes, bytes]:
    owner = _key(owner)
    salt = _fixed(salt, 32)
    template = SDK_ROOT / "examples" / "native_account" / "main.c"
    source = "#define INITIAL_OWNER_BYTES " + ",".join(map(str, owner)) + "\n"
    _, code = compile_address(source + template.read_text(encoding="utf-8"))
    code += salt + chain.NATIVE_ACCOUNT_MARKER
    return smartcontract.contract_address(code), code


def transfer(target: bytes, amount: int) -> bytes:
    if amount <= 0:
        raise ValueError("Amount must be positive")
    return b"\x01" + _fixed(target, 20) + _uint(amount, 32)


def call(target: bytes, gas: int, data: bytes = b"") -> bytes:
    if not isinstance(data, bytes) or len(data) > 1024 or not 0 < gas <= chain.MAX_TX_GAS:
        raise ValueError("Invalid call gas or data")
    return b"\x02" + _fixed(target, 20) + _uint(gas, 4) + data


def rotate(owner: bytes) -> bytes:
    return b"\x03" + _key(owner)


def session(key: bytes, target: bytes, selector: bytes, valid_until: int,
            max_call_gas: int) -> bytes:
    if not valid_until or not 0 < max_call_gas <= chain.MAX_TX_GAS:
        raise ValueError("Invalid session expiry or gas cap")
    return (b"\x04" + _key(key) + _fixed(target, 20) + _fixed(selector, 4)
            + _uint(valid_until, 4) + _uint(max_call_gas, 4))


def revoke() -> bytes:
    return b"\x05"


def guardians(threshold: int, keys: Sequence[bytes]) -> bytes:
    count = len(keys)
    if (count or threshold) and (
        not 1 <= threshold <= count <= 5 or len(set(keys)) != count
    ):
        raise ValueError("Invalid guardian quorum")
    return b"\x06" + _uint(threshold, 1) + _uint(count, 1) + b"".join(map(_key, keys))


def recover(owner: bytes) -> bytes:
    return b"\x07" + _key(owner)


def describe_action(action: bytes) -> dict:
    """Decode and validate full action bytes before displaying them for approval."""
    if not action:
        raise ValueError("Missing action")
    method, payload = action[0], action[1:]
    if method == 1 and len(payload) == 52:
        target, amount = payload[:20], int.from_bytes(payload[20:], "little")
        transfer(target, amount)
        return {"method": "transfer", "target": target.hex(), "amount": amount}
    if method == 2 and 24 <= len(payload) <= 1048:
        target, gas = payload[:20], int.from_bytes(payload[20:24], "little")
        data = payload[24:]
        call(target, gas, data)
        return {"method": "call", "target": target.hex(), "gas": gas, "data": data.hex()}
    if method in (3, 7) and len(payload) == 32:
        _key(payload)
        return {"method": "rotate" if method == 3 else "recover", "owner": payload.hex()}
    if method == 4 and len(payload) == 64:
        key, target, selector = payload[:32], payload[32:52], payload[52:56]
        expiry = int.from_bytes(payload[56:60], "little")
        gas = int.from_bytes(payload[60:], "little")
        session(key, target, selector, expiry, gas)
        return {"method": "session", "key": key.hex(), "target": target.hex(),
                "selector": selector.hex(), "valid_until": expiry, "max_call_gas": gas}
    if method == 5 and not payload:
        return {"method": "revoke"}
    if method == 6 and len(payload) >= 2 and len(payload) == 2 + payload[1] * 32:
        keys = [payload[i:i+32] for i in range(2, len(payload), 32)]
        guardians(payload[0], keys)
        return {"method": "guardians", "threshold": payload[0], "keys": [k.hex() for k in keys]}
    raise ValueError("Invalid native action")


def unsigned(account: bytes, payer: bytes, nonce: int, action: bytes, gas: int = 2_000_000,
             gas_price: int = 1) -> chain.Transaction:
    describe_action(action)
    _uint(nonce, 8)
    _uint(gas, 8)
    _uint(gas_price, 8)
    if not chain.NATIVE_VALIDATION_GAS < gas <= chain.MAX_TX_GAS or gas_price < 1:
        raise ValueError("Invalid transaction gas or price")
    return chain.Transaction(_fixed(account, 20), _fixed(payer, 20), 0,
                             kind=chain.TX_ACCOUNT_OPERATION,
                             nonce=nonce, data=action, gas=gas, gas_price=gas_price)


def _check_unsigned(tx: chain.Transaction) -> None:
    expected = unsigned(tx.sender, tx.receiver, tx.nonce, tx.data, tx.gas, tx.gas_price)
    if tx != expected:
        raise ValueError("Expected an unsigned native transaction")


def approve(tx: chain.Transaction, wallet: identity.Wallet) -> bytes:
    _check_unsigned(tx)
    return wallet.public_key + wallet.sign(chain.native_digest(tx))


def finalize(tx: chain.Transaction, approvals: Sequence[bytes],
             wallet: identity.Wallet) -> chain.Transaction:
    _check_unsigned(tx)
    if tx.receiver != tx.sender and tx.receiver != wallet.address:
        raise ValueError("Transaction fee payer does not match the signing wallet")
    if not 1 <= len(approvals) <= 10:
        raise ValueError("Expected 1 to 10 approvals")
    digest = chain.native_digest(tx)
    seen = set()
    for proof in approvals:
        key = _fixed(proof, 96)[:32]
        if key in seen or not identity.verify(key, digest, proof[32:]):
            raise ValueError("Duplicate or invalid approval")
        seen.add(key)
    return replace(tx, additional_info=b"".join(approvals)).signed(wallet)
