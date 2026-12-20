/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "syscalls.h"

#ifndef INITIAL_OWNER_BYTES
#error "Supply the initial owner's 32 public key bytes when building this wallet"
#endif
#ifndef ACCOUNT_DOMAIN_BYTES
#error "Supply a 32-byte network and account domain when building this wallet"
#endif

#define MAX_OWNERS 10
#define MAX_ACTIONS 8
#define MAX_ACTION_DATA 1024
#define MAX_BODY (6 + MAX_ACTIONS * (29 + MAX_ACTION_DATA))

enum { COUNT = 1, THRESHOLD, NONCE, LOCK, OWNER_BASE = 16 };
enum { GET_NONCE, GET_THRESHOLD, GET_COUNT, BATCH, ROTATE };

static const uint8_t initial_owner[32] = { INITIAL_OWNER_BYTES };
static const uint8_t account_domain[32] = { ACCOUNT_DOMAIN_BYTES };
static const uint8_t signing_prefix[] = "dochacoin:smart-account:v1";
static uint8_t scratch[64] __attribute__((aligned(64)));
#define BUFFER ((vaddr_t)scratch)

static uint8_t message[sizeof(signing_prefix) - 1 + 32 + 20 + MAX_BODY];
#define BODY_HEADER (sizeof(signing_prefix) - 1 + 32 + 20)
#define BODY (message + BODY_HEADER)

static void read_exact(void *dst, uint32_t offset, uint32_t size) {
    if (calldatacopy((vaddr_t)dst, offset, size) != size) revert();
}

static uint32_t read_u32(const uint8_t *value) {
    return (uint32_t)value[0] | ((uint32_t)value[1] << 8) |
           ((uint32_t)value[2] << 16) | ((uint32_t)value[3] << 24);
}

static void get_owner(uint32_t index, uint32_t configured, uint8_t *owner) {
    if (!configured) {
        memcpy(owner, initial_owner, 32);
        return;
    }
    sload32(OWNER_BASE + index, BUFFER);
    memcpy(owner, scratch, 32);
}

static void authorize(uint32_t configured, uint32_t threshold, uint32_t body_len) {
    uint8_t digest[32];
    memcpy(message, signing_prefix, sizeof(signing_prefix) - 1);
    memcpy(message + sizeof(signing_prefix) - 1, account_domain, 32);
    address((vaddr_t)(message + sizeof(signing_prefix) - 1 + 32));
    blake3((vaddr_t)message, BODY_HEADER + body_len, (vaddr_t)digest);

    uint32_t seen = 0;
    uint32_t count = configured ? configured : 1;
    for (uint32_t i = 0; i < threshold; ++i) {
        uint8_t blob[96], owner[32];
        read_exact(blob, body_len + i * sizeof(blob), sizeof(blob));
        uint32_t j;
        for (j = 0; j < count; ++j) {
            get_owner(j, configured, owner);
            if (!memcmp(owner, blob, sizeof(owner))) break;
        }
        if (j == count || (seen & (1u << j))) revert();
        if (!sigverify((vaddr_t)blob, (vaddr_t)digest, sizeof(digest))) revert();
        seen |= 1u << j;
    }
}

static void rotate(uint32_t body_len) {
    if (body_len < 7) revert();
    uint32_t threshold = BODY[5], count = BODY[6];
    if (!threshold || threshold > count || count > MAX_OWNERS ||
        body_len != 7 + count * 32) revert();
    const uint8_t *owners = BODY + 7;
    for (uint32_t i = 0; i < count; ++i) {
        u256 key = {{OWNER_BASE + i}}, owner;
        memcpy(&owner, owners + i * 32, sizeof(owner));
        for (uint32_t j = 0; j < i; ++j)
            if (!memcmp(&owner, owners + j * 32, sizeof(owner))) revert();
        sstore256(&key, &owner, BUFFER);
    }
    sstore32(COUNT, count, BUFFER);
    sstore32(THRESHOLD, threshold, BUFFER);
}

static void batch(uint32_t body_len) {
    uint32_t count = BODY[5], offset = 6;
    if (!count || count > MAX_ACTIONS) revert();
    for (uint32_t i = 0; i < count; ++i) {
        if (body_len - offset < 21) revert();
        uint8_t method = BODY[offset++];
        address_t target;
        memcpy(&target, BODY + offset, sizeof(target));
        offset += sizeof(target);
        if (method == 0) {
            u256 amount;
            if (body_len - offset < sizeof(amount)) revert();
            memcpy(&amount, BODY + offset, sizeof(amount));
            offset += sizeof(amount);
            if (!transfer(&target, &amount)) revert();
        } else if (method == 1) {
            if (body_len - offset < 8) revert();
            uint32_t gas = read_u32(BODY + offset);
            uint32_t size = read_u32(BODY + offset + 4);
            offset += 8;
            if (!gas || size > MAX_ACTION_DATA || size > body_len - offset) revert();
            if (!call(&target, BODY + offset, size, gas, 0)) revert();
            offset += size;
        } else {
            revert();
        }
    }
    if (offset != body_len) revert();
}

int main(void) {
    if (sload32(LOCK, BUFFER)) revert();
    uint32_t len = calldatalen();
    if (!len) revert();

    uint8_t method;
    read_exact(&method, 0, 1);
    uint32_t configured = sload32(COUNT, BUFFER);
    uint32_t threshold = configured ? sload32(THRESHOLD, BUFFER) : 1;
    uint32_t nonce = sload32(NONCE, BUFFER);
    if (len == 1) {
        switch (method) {
            case GET_NONCE: return_(nonce);
            case GET_THRESHOLD: return_(threshold);
            case GET_COUNT: return_(configured ? configured : 1);
            default: revert();
        }
    }

    if (method != BATCH && method != ROTATE) revert();
    if (chain_id() != ACCOUNT_CHAIN_ID) revert();
    if (len < 6 + threshold * 96 || len > MAX_BODY + threshold * 96) revert();
    uint32_t body_len = len - threshold * 96;
    read_exact(BODY, 0, body_len);
    if (nonce == 0xffffffffu || read_u32(BODY + 1) != nonce) revert();
    authorize(configured, threshold, body_len);

    // All writes, including nonce and nested transfers/calls, revert together.
    sstore32(LOCK, 1, BUFFER);
    sstore32(NONCE, nonce + 1, BUFFER);
    if (method == BATCH) batch(body_len);
    else rotate(body_len);
    sstore32(LOCK, 0, BUFFER);
    return_(1);
}
