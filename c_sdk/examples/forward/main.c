/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "syscalls.h"

// Input: raw 20-byte target address followed by up to 256 payload bytes.
int main(void) {
    address_t target;
    uint8_t payload[256];
    uint32_t result;
    uint32_t size = calldatalen();
    if (size < sizeof(target) || size > sizeof(target) + sizeof(payload))
        revert();
    calldatacopy((vaddr_t)&target, 0, sizeof(target));
    size -= sizeof(target);
    calldatacopy((vaddr_t)payload, sizeof(target), size);
    if (!call(&target, payload, size, 100000, &result))
        revert();
    return_(result);
}
