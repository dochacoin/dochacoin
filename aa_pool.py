# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded in-memory operation pool and transaction bundling."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

import chain
from aa import UserOperation, encode_bundle
from smart_rpc import RpcController

MAX_BUNDLE_OPS = 8
MAX_POOL_OPS = 256
MAX_HISTORY = 1024
POOL_TTL = 600


def _hex(value: str, size: int) -> bytes:
    result = bytes.fromhex(value.removeprefix("0x"))
    if len(result) != size:
        raise ValueError(f"Expected {size} bytes")
    return result


@dataclass
class _Record:
    op: UserOperation
    deadline: float
    status: str = "queued"
    txid: str | None = None
    receipt: dict | None = None


class Bundler:
    """Serialize submissions and validate every bundle against current RPC state."""

    def __init__(self, controller: RpcController, entry_point: str, sponsor_key: str):
        self.controller = controller
        self.entry_point = _hex(entry_point, 20)
        self.sponsor_key = _hex(sponsor_key, 32)
        self._records: OrderedDict[str, _Record] = OrderedDict()
        self._lock = threading.RLock()

    def _validate(self, op: UserOperation, height: int) -> None:
        op.validate()
        if op.entry_point != self.entry_point or op.sponsor_key != self.sponsor_key:
            raise ValueError("Untrusted EntryPoint or sponsor")
        if op.bundler != self.controller.wallet.address:
            raise ValueError("Grant is bound to another bundler")
        if not op.valid_after <= height <= op.valid_until:
            raise ValueError("Grant is outside its valid block range")
        if not op.call_gas < op.fee <= chain.MAX_TX_GAS:
            raise ValueError("Invalid sponsored gas budget")

    def _height(self) -> int:
        if not self.controller.aa_v2_active():
            raise ValueError("AA v0.2 is not active")
        return self.controller.height() + 1

    def _simulate(self, ops: list[UserOperation]) -> bool:
        gas = sum(op.fee for op in ops)
        if gas > self.controller.balance(self.controller.wallet.address.hex()):
            raise ValueError("Bundler has insufficient balance to front transaction gas")
        return self.controller.aa_simulate(
            self.entry_point.hex(), encode_bundle(ops), gas
        ) == (1).to_bytes(8, "big")

    def simulate(self, op: UserOperation) -> dict:
        with self._lock:
            height = self._height()
            self._validate(op, height)
            if not self._simulate([op]):
                raise ValueError("Operation simulation failed")
            return {"userOperationHash": op.digest().hex(), "success": True,
                    "gas": op.fee, "blockHeight": height}

    def _refresh(self, record: _Record, cache: dict[str, dict | None] | None = None) -> None:
        if record.txid is None:
            return
        if cache is not None and record.txid in cache:
            receipt = cache[record.txid]
        else:
            receipt = self.controller.receipt(record.txid)
            if cache is not None:
                cache[record.txid] = receipt
        if receipt is None:
            if record.receipt is not None:
                record.status = "reorged"
            record.receipt = None
        else:
            record.receipt = receipt
            record.status = "included" if int(receipt["status"], 16) == 1 else "reverted"

    def _expire(self, height: int) -> None:
        now = time.monotonic()
        for record in self._records.values():
            if record.status == "queued" and (
                record.deadline <= now or record.op.valid_until < height
            ):
                record.status = "expired"

    def _trim(self) -> None:
        while len(self._records) >= MAX_HISTORY:
            removable = next(
                (key for key, record in self._records.items() if record.status not in
                 ("queued", "submitted", "uncertain", "reorged")), None
            )
            if removable is None:
                raise ValueError("Bundler history is full")
            del self._records[removable]

    def send(self, op: UserOperation) -> str:
        with self._lock:
            height = self._height()
            self._expire(height)
            self._validate(op, height)
            key = op.digest().hex()
            if key in self._records:
                return key
            for record in self._records.values():
                if record.status in ("queued", "submitted", "uncertain", "reorged") and (
                    record.op.account, record.op.nonce
                ) == (op.account, op.nonce):
                    raise ValueError("Wallet nonce already reserved in operation pool")
            if sum(record.status == "queued" for record in self._records.values()) >= MAX_POOL_OPS:
                raise ValueError("Operation pool is full")
            if not self._simulate([op]):
                raise ValueError("Operation simulation failed")
            self._trim()
            self._records[key] = _Record(op, time.monotonic() + POOL_TTL)
            return key

    def flush(self) -> str | None:
        with self._lock:
            if not any(r.status in ("queued", "submitted", "uncertain", "reorged")
                       for r in self._records.values()):
                return None
            height = self._height()
            self._expire(height)
            # One outstanding transaction avoids simulating against state that
            # cannot account for earlier pending bundle effects.
            cache: dict[str, dict | None] = {}
            for record in self._records.values():
                if record.status in ("submitted", "reorged"):
                    self._refresh(record, cache)
                if record.status in ("submitted", "uncertain", "reorged"):
                    if record.deadline > time.monotonic() and record.op.valid_until >= height:
                        return None
                    record.status = "unconfirmed"

            selected: list[_Record] = []
            total = 0
            available = self.controller.balance(self.controller.wallet.address.hex())
            for record in self._records.values():
                if record.status != "queued":
                    continue
                op = record.op
                try:
                    self._validate(op, height)
                except ValueError:
                    record.status = "invalid"
                    continue
                if total + op.fee > min(chain.MAX_TX_GAS, available):
                    continue
                if not self._simulate([op]):
                    record.status = "invalid"
                    continue
                if selected and not self._simulate([r.op for r in selected] + [op]):
                    # Conflicting with a selected operation. Re-evaluate after
                    # that transaction settles, without poisoning this batch.
                    continue
                selected.append(record)
                total += op.fee
                if len(selected) == MAX_BUNDLE_OPS:
                    break
            if not selected:
                return None
            payload = encode_bundle([record.op for record in selected])
            for record in selected:
                record.status = "uncertain"
                record.deadline = time.monotonic() + POOL_TTL
            # RPC errors may occur after acceptance. Retain these operations
            # without automatic re-submission even when no hash is returned.
            txid = self.controller.call(self.entry_point.hex(), payload, total)
            for record in selected:
                record.status = "submitted"
                record.txid = txid
            return txid

    def get(self, hash_hex: str) -> dict | None:
        with self._lock:
            key = _hex(hash_hex, 32).hex()
            record = self._records.get(key)
            if record is None:
                return None
            self._refresh(record)
            return {"userOperation": record.op.to_dict(), "userOperationHash": key,
                    "status": record.status, "transactionHash": record.txid}

    def receipt(self, hash_hex: str) -> dict | None:
        with self._lock:
            key = _hex(hash_hex, 32).hex()
            record = self._records.get(key)
            if record is None:
                return None
            self._refresh(record)
            if record.receipt is None:
                return None
            return {"userOperationHash": key, "transactionHash": record.txid,
                    "success": record.status == "included", "receipt": record.receipt}
