# SPDX-License-Identifier: GPL-3.0-or-later
"""Signed sponsorship grants and the EntryPoint wire format."""

from dataclasses import dataclass, replace
from struct import pack

from blake3 import blake3

import identity
import smartcontract
from c_sdk.build import SDK_ROOT
from c_sdk.smart_account import compile_address


def build_paymaster(sponsor_key: bytes) -> tuple[bytes, bytes]:
    if len(sponsor_key) != 32:
        raise ValueError("Expected a 32-byte sponsor public key")
    owner = identity.address_from_pubkey(sponsor_key)
    source = (SDK_ROOT / "examples" / "paymaster" / "main.c").read_text(encoding="utf-8")
    source = f"#define ACCOUNT_CHAIN_ID {smartcontract.CHAIN_ID}u\n" + source
    for name, data in (("SPONSOR_KEY_BYTES", sponsor_key), ("SPONSOR_ADDRESS_BYTES", owner)):
        source = f"#define {name} {','.join(map(str, data))}\n" + source
    return compile_address(source)


def withdraw(amount: int) -> bytes:
    if type(amount) is not int or not 0 < amount < 2**256:
        raise ValueError("Expected a positive uint256 withdrawal")
    return b"\x02" + amount.to_bytes(32, "little")


@dataclass(frozen=True)
class UserOperation:
    entry_point: bytes
    account: bytes
    bundler: bytes
    sponsor_key: bytes
    calldata: bytes
    valid_after: int
    valid_until: int
    call_gas: int
    fee: int
    signature: bytes = b""

    @property
    def nonce(self) -> int:
        return int.from_bytes(self.calldata[1:5], "little")

    def unsigned(self) -> bytes:
        for value in (self.entry_point, self.account, self.bundler):
            if not isinstance(value, bytes) or len(value) != 20:
                raise ValueError("Expected 20-byte addresses")
        if not isinstance(self.sponsor_key, bytes) or len(self.sponsor_key) != 32:
            raise ValueError("Invalid sponsor public key")
        if not isinstance(self.calldata, bytes) or not 102 <= len(self.calldata) <= 9390:
            raise ValueError("Invalid signed account calldata length")
        if self.calldata[0] not in (3, 4):
            raise ValueError("Expected a wallet batch or rotation")
        values = (self.valid_after, self.valid_until, self.call_gas, self.fee)
        if any(type(v) is not int for v in values):
            raise ValueError("Expected integer heights, gas and fee")
        if not 1 <= self.valid_after <= self.valid_until < 2**32:
            raise ValueError("Invalid height interval")
        if not 0 < self.call_gas < self.fee <= 10_000_000:
            raise ValueError("Expected 0 < call_gas < fee <= 10000000")
        header = pack("<5I", *values, len(self.calldata))
        return self.account + self.bundler + header + self.calldata

    def digest(self) -> bytes:
        raw = self.unsigned()
        return blake3(b"dochacoin:paymaster:v1" + pack("<I", smartcontract.CHAIN_ID)
                      + self.entry_point + raw).digest()

    def sign(self, wallet: identity.Wallet) -> "UserOperation":
        if wallet.public_key != self.sponsor_key:
            raise ValueError("Wrong sponsor key")
        return replace(self, signature=wallet.sign(self.digest()))

    def validate(self) -> None:
        if not identity.verify(self.sponsor_key, self.digest(), self.signature):
            raise ValueError("Invalid sponsor signature")

    def to_dict(self) -> dict:
        return {k: v.hex() if isinstance(v, bytes) else v for k, v in vars(self).items()}

    @classmethod
    def from_dict(cls, data: dict) -> "UserOperation":
        if not isinstance(data, dict) or set(data) != set(cls.__annotations__):
            raise ValueError("Unexpected UserOperation fields")
        fields = data.copy()
        for name in ("entry_point", "account", "bundler", "sponsor_key", "calldata", "signature"):
            value = fields[name]
            if not isinstance(value, str):
                raise ValueError(f"Expected hex {name}")
            fields[name] = bytes.fromhex(value.removeprefix("0x"))
        op = cls(**fields)
        op.validate()
        return op


def encode_bundle(ops: list[UserOperation]) -> bytes:
    if not 1 <= len(ops) <= 8:
        raise ValueError("Expected 1 to 8 operations")
    if sum(op.fee for op in ops) > 10_000_000:
        raise ValueError("Bundle exceeds outer gas limit")
    output = bytearray([1, len(ops)])
    for op in ops:
        op.validate()
        if (op.entry_point, op.bundler, op.sponsor_key) != (
            ops[0].entry_point, ops[0].bundler, ops[0].sponsor_key
        ):
            raise ValueError("Mixed bundle destinations or sponsors")
        output.extend(op.unsigned())
        output.extend(op.signature)
    return bytes(output)
