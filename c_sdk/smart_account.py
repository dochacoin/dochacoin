# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile smart accounts and collect independent approvals for DVM calls."""

import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from blake3 import blake3

import identity
import smartcontract
from c_sdk.build import SDK_ROOT, compile_contract


def _fixed(value: bytes, size: int) -> bytes:
    if not isinstance(value, bytes) or len(value) != size:
        raise ValueError(f"expected {size} bytes")
    return value


def _uint(value: int, size: int) -> bytes:
    if not 0 <= value < 1 << (8 * size):
        raise ValueError(f"value outside uint{8 * size}")
    return value.to_bytes(size, "little")


@dataclass(frozen=True)
class Account:
    address: bytes
    domain: bytes

    def digest(self, body: bytes) -> bytes:
        return blake3(b"dochacoin:smart-account:v1" + _fixed(self.domain, 32)
                      + _fixed(self.address, 20) + body).digest()

    def approve(self, body: bytes, owner: identity.Wallet) -> bytes:
        return owner.public_key + owner.sign(self.digest(body))

    def encode(self, body: bytes, approvals: Sequence[bytes]) -> bytes:
        """DVM enforces membership and quorum."""
        if not 1 <= len(approvals) <= 10:
            raise ValueError("expected 1 to 10 approvals")
        seen = set()
        digest = self.digest(body)
        for blob in approvals:
            key = _fixed(blob, 96)[:32]
            if key in seen or not identity.verify(key, digest, blob[32:]):
                raise ValueError("duplicate or invalid approval")
            seen.add(key)
        return body + b"".join(approvals)


def build_account(owner: bytes, salt: bytes, *,
                  chain_id: int = smartcontract.CHAIN_ID) -> tuple[Account, bytes]:
    if not 0 < chain_id < 2**32:
        raise ValueError("chain ID must be a nonzero uint32")
    domain = blake3(b"dochacoin:account-domain:v1" + _uint(chain_id, 8)
                    + _fixed(salt, 32)).digest()
    template = SDK_ROOT / "examples" / "smart_account" / "main.c"
    source = f"#define ACCOUNT_CHAIN_ID {int(chain_id)}u\n" + template.read_text(encoding="utf-8")
    for name, value in (("INITIAL_OWNER_BYTES", _fixed(owner, 32)),
                        ("ACCOUNT_DOMAIN_BYTES", domain)):
        source = f"#define {name} {','.join(map(str, value))}\n" + source
    address, code = compile_address(source)
    return Account(address, domain), code


def compile_address(source: str) -> tuple[bytes, bytes]:
    with tempfile.TemporaryDirectory(dir=SDK_ROOT.parent) as folder:
        src = Path(folder) / "wallet.c"
        out = Path(folder) / "wallet.bin"
        src.write_text(source, encoding="utf-8")
        if not compile_contract(src, out):
            raise RuntimeError("contract compilation failed")
        code = out.read_bytes()
    return smartcontract.contract_address(code), code


def transfer(receiver: bytes, amount: int) -> bytes:
    if amount <= 0:
        raise ValueError("amount must be positive")
    return b"\x00" + _fixed(receiver, 20) + _uint(amount, 32)


def call(target: bytes, gas: int, data: bytes = b"") -> bytes:
    if not gas or len(data) > 1024:
        raise ValueError("call requires gas and at most 1024 bytes of data")
    return b"\x01" + _fixed(target, 20) + _uint(gas, 4) + _uint(len(data), 4) + data


def batch(nonce: int, actions: Sequence[bytes]) -> bytes:
    if not 1 <= len(actions) <= 8:
        raise ValueError("expected 1 to 8 actions")
    return b"\x03" + _uint(nonce, 4) + bytes([len(actions)]) + b"".join(actions)


def rotate(nonce: int, threshold: int, owners: Sequence[bytes]) -> bytes:
    if not 1 <= threshold <= len(owners) <= 10 or len(set(owners)) != len(owners):
        raise ValueError("invalid quorum or duplicate owner")
    return (b"\x04" + _uint(nonce, 4) + bytes([threshold, len(owners)])
            + b"".join(_fixed(key, 32) for key in owners))
