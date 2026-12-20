// SPDX-License-Identifier: GPL-3.0-or-later
#include "syscalls.h"

// Fixed membership approval demo. DVM has no cross-contract execution syscall.
#define MAX_OWNERS 10
#define COUNT 1
#define THRESHOLD 2
#define NONCE 3
#define APPROVED 4
#define OWNER_BASE 16

static uint8_t scratch[64] __attribute__((aligned(64)));
#define BUFFER ((vaddr_t)scratch)

static void read_exact(void *dst, uint32_t offset, uint32_t size) {
    if (calldatacopy((vaddr_t)dst, offset, size) != size) revert();
}

static void initialize(uint32_t len) {
    uint8_t threshold = 1, count = 1;
    address_t owners[MAX_OWNERS];
    if (!len) {
        caller((vaddr_t)&owners[0]);
    } else {
        read_exact(&threshold, 1, 1);
        read_exact(&count, 2, 1);
        if (!threshold || threshold > count || count > MAX_OWNERS ||
            len != 3 + count * sizeof(address_t)) revert();
        read_exact(owners, 3, len - 3);
    }
    for (unsigned i = 0; i < count; ++i) {
        for (unsigned j = 0; j < i; ++j)
            if (!memcmp(&owners[i], &owners[j], sizeof(address_t))) revert();
        u256 key = {{OWNER_BASE + i}}, value = {{0}};
        memcpy(&value, &owners[i], sizeof(address_t));
        sstore256(&key, &value, BUFFER);
    }
    sstore32(COUNT, count, BUFFER);
    sstore32(THRESHOLD, threshold, BUFFER);
    return_(1);
}

static void approve(uint32_t len, uint32_t count, uint32_t threshold) {
    if (len != 33 + threshold * 96) revert();
    uint32_t nonce = sload32(NONCE, BUFFER);
    if (nonce == 0xffffffffu) revert();
    uint8_t message[56];
    address((vaddr_t)message);
    memcpy(message + 20, &nonce, 4);
    read_exact(message + 24, 1, 32);

    uint32_t seen = 0;
    for (unsigned i = 0; i < threshold; ++i) {
        uint8_t blob[96], preimage[50] = "dochacoin:address:", hash[32];
        read_exact(blob, 33 + i * sizeof(blob), sizeof(blob));
        if (!sigverify((vaddr_t)blob, (vaddr_t)message, sizeof(message))) revert();
        memcpy(preimage + 18, blob, 32);
        blake3((vaddr_t)preimage, sizeof(preimage), (vaddr_t)hash);
        unsigned j;
        for (j = 0; j < count; ++j) {
            sload32(OWNER_BASE + j, BUFFER);
            if (!memcmp(scratch, hash, sizeof(address_t))) break;
        }
        if (j == count || (seen & (1u << j))) revert();
        seen |= 1u << j;
    }
    u256 key = {{APPROVED}}, digest;
    memcpy(&digest, message + 24, sizeof(digest));
    sstore256(&key, &digest, BUFFER);
    sstore32(NONCE, nonce + 1, BUFFER);
    return_(1);
}

int main(void) {
    uint32_t len = calldatalen(), count = sload32(COUNT, BUFFER);
    uint8_t method = 0;
    if (len) read_exact(&method, 0, 1);
    if (!count && !method) initialize(len);
    if (!count) revert();
    uint32_t threshold = sload32(THRESHOLD, BUFFER);
    if (method == 8) approve(len, count, threshold);
    if (len != 1) revert();
    switch (method) {
        case 5: return_(count);
        case 6: return_(threshold);
        case 7: return_(sload32(NONCE, BUFFER));
        default: revert();
    }
}
