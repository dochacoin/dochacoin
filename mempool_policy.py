# SPDX-License-Identifier: GPL-3.0-or-later
"""Nonce dependencies and fee ordering for pending transactions."""

from __future__ import annotations

import heapq
from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chain import Transaction


def eviction_candidate(pending: list[Transaction], incoming: Transaction) -> Transaction | None:
    """Only another sender's highest nonce can be removed without creating a gap."""
    tails: dict[bytes, Transaction] = {}
    for tx in pending:
        if tx.sender == incoming.sender:
            continue
        if tx.sender not in tails or tails[tx.sender].nonce < tx.nonce:
            tails[tx.sender] = tx
    victim = min(tails.values(), key=lambda tx: tx.gas_price, default=None)
    if victim is None or victim.gas_price >= incoming.gas_price:
        return None
    return victim


def fee_order(pending: list[Transaction]) -> Iterator[Transaction]:
    """Choose the highest fee among queue heads, preserving each sender's nonce order."""
    queues: dict[bytes, list[Transaction]] = {}
    for tx in pending:
        queues.setdefault(bytes(tx.sender), []).append(tx)
    ready = []
    for index, queue in enumerate(queues.values()):
        queue.sort(key=lambda item: item.nonce, reverse=True)
        ready.append((-queue[-1].gas_price, index, queue))
    heapq.heapify(ready)
    while ready:
        _, index, queue = heapq.heappop(ready)
        yield queue.pop()
        if queue:
            heapq.heappush(ready, (-queue[-1].gas_price, index, queue))
