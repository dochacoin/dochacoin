/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "syscalls.h"

#ifndef INITIAL_OWNER_BYTES
#error "Supply the initial owner's 32 public key bytes"
#endif

#define MAX_DATA 1024u
#define MAX_ACTION (25u + MAX_DATA)
#define MAX_GUARDIANS 5u
#define MAX_CALL_GAS 10000000u

enum {
    VERSION, TRANSFER, CALL, ROTATE, SESSION, REVOKE, GUARDIANS, RECOVER,
    GUARDIAN_COUNT, GUARDIAN_THRESHOLD, SESSION_ACTIVE
};
enum {
    OWNER = 1, SESSION_KEY, SESSION_TARGET, SESSION_SELECTOR, SESSION_EXPIRY,
    SESSION_GAS, COUNT, THRESHOLD, GUARDIAN_BASE = 16
};

static const uint8_t initial_owner[32] = { INITIAL_OWNER_BYTES };
static uint8_t scratch[64] __attribute__((aligned(64)));
#define BUFFER ((vaddr_t)scratch)
static uint8_t action[MAX_ACTION];

static void read_exact(void *dst, uint32_t offset, uint32_t size) {
    if (calldatacopy((vaddr_t)dst, offset, size) != size) revert();
}

static uint32_t read_u32(const uint8_t *data) {
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static int nonzero(const uint8_t *data, uint32_t size) {
    for (uint32_t i = 0; i < size; ++i)
        if (data[i]) return 1;
    return 0;
}

static void load_bytes(uint32_t slot, void *out, uint32_t size) {
    sload32(slot, BUFFER);
    memcpy(out, scratch, size);
}

static void store_bytes(uint32_t slot, const void *data, uint32_t size) {
    u256 key = {{slot}}, value = {{0}};
    memcpy(&value, data, size);
    sstore256(&key, &value, BUFFER);
}

static void clear_session(void) {
    sstore32(SESSION_EXPIRY, 0, BUFFER);
}

static void get_owner(uint8_t *out) {
    load_bytes(OWNER, out, 32);
    if (!nonzero(out, 32)) memcpy(out, initial_owner, 32);
}

static int session_active(void) {
    uint32_t height = block_height();
    uint32_t expiry = sload32(SESSION_EXPIRY, BUFFER);
    return height && expiry && height <= expiry;
}

static void check_action(uint32_t len) {
    if (!len || len > MAX_ACTION) revert();
    switch (action[0]) {
        case TRANSFER:
            if (len != 53 || !nonzero(action + 21, 32)) revert();
            break;
        case CALL:
            if (len < 25 || !read_u32(action + 21) ||
                read_u32(action + 21) > MAX_CALL_GAS) revert();
            break;
        case ROTATE:
        case RECOVER:
            if (len != 33 || !nonzero(action + 1, 32)) revert();
            break;
        case SESSION:
            if (len != 65 || !nonzero(action + 1, 32) ||
                !block_height() || read_u32(action + 57) < block_height() ||
                !read_u32(action + 61) || read_u32(action + 61) > MAX_CALL_GAS) revert();
            break;
        case REVOKE:
            if (len != 1) revert();
            break;
        case GUARDIANS: {
            if (len < 3) revert();
            uint32_t threshold = action[1], count = action[2];
            if (count > MAX_GUARDIANS || threshold > count ||
                (!threshold && count) || len != 3 + count * 32) revert();
            for (uint32_t i = 0; i < count; ++i) {
                const uint8_t *key = action + 3 + i * 32;
                if (!nonzero(key, 32)) revert();
                for (uint32_t j = 0; j < i; ++j)
                    if (!memcmp(key, action + 3 + j * 32, 32)) revert();
            }
            break;
        }
        default: revert();
    }
}

static int session_authorized(const uint8_t *key, uint32_t len) {
    if (action[0] != CALL || len < 29 || !session_active()) return 0;
    address_t payer, own;
    caller((vaddr_t)&payer);
    address((vaddr_t)&own);
    if (!memcmp(&payer, &own, sizeof(own))) return 0;
    uint8_t stored_key[32], target[20], selector[4];
    load_bytes(SESSION_KEY, stored_key, 32);
    load_bytes(SESSION_TARGET, target, 20);
    load_bytes(SESSION_SELECTOR, selector, 4);
    return !memcmp(key, stored_key, 32) &&
           !memcmp(action + 1, target, 20) &&
           !memcmp(action + 25, selector, 4) &&
           read_u32(action + 21) <= sload32(SESSION_GAS, BUFFER);
}

static void authorize_recovery(const uint8_t *digest, uint32_t offset, uint32_t proof_len) {
    uint32_t threshold = sload32(THRESHOLD, BUFFER);
    uint32_t guardians = sload32(COUNT, BUFFER), seen = 0;
    if (!threshold || proof_len != threshold * 96 || guardians > MAX_GUARDIANS ||
        threshold > guardians) revert();
    for (uint32_t i = 0; i < threshold; ++i) {
        uint8_t blob[96], key[32];
        read_exact(blob, offset + i * 96, 96);
        uint32_t j;
        for (j = 0; j < guardians; ++j) {
            load_bytes(GUARDIAN_BASE + j, key, 32);
            if (!memcmp(key, blob, 32)) break;
        }
        if (j == guardians || (seen & (1u << j)) ||
            !sigverify((vaddr_t)blob, (vaddr_t)digest, 32)) revert();
        seen |= 1u << j;
    }
}

static void validate(uint32_t len) {
    uint8_t digest[32], length[4];
    if (len < 36 + 1 + 96) revert();
    read_exact(digest, 0, 32);
    read_exact(length, 32, 4);
    uint32_t action_len = read_u32(length);
    if (!action_len || action_len > MAX_ACTION || len < 36 + action_len) revert();
    uint32_t offset = 36 + action_len, proof_len = len - offset;
    if (!proof_len || proof_len > 10 * 96) revert();
    read_exact(action, 36, action_len);
    check_action(action_len);
    if (action[0] == RECOVER) {
        authorize_recovery(digest, offset, proof_len);
    } else {
        uint8_t blob[96], owner[32];
        if (proof_len != sizeof(blob)) revert();
        read_exact(blob, offset, sizeof(blob));
        get_owner(owner);
        if ((!nonzero(owner, 32) || memcmp(blob, owner, 32)) &&
            !session_authorized(blob, action_len)) revert();
        if (!sigverify((vaddr_t)blob, (vaddr_t)digest, 32)) revert();
    }
    return_(1);
}

static void execute(uint32_t len) {
    if (!len || len > MAX_ACTION) revert();
    read_exact(action, 0, len);
    check_action(len);
    switch (action[0]) {
        case TRANSFER: {
            address_t target;
            u256 amount;
            memcpy(&target, action + 1, sizeof(target));
            memcpy(&amount, action + 21, sizeof(amount));
            if (!transfer(&target, &amount)) revert();
            break;
        }
        case CALL: {
            address_t target;
            memcpy(&target, action + 1, sizeof(target));
            if (!call(&target, action + 25, len - 25, read_u32(action + 21), 0)) revert();
            break;
        }
        case RECOVER:
            sstore32(COUNT, 0, BUFFER);
            sstore32(THRESHOLD, 0, BUFFER);
            /* fall through */
        case ROTATE:
            store_bytes(OWNER, action + 1, 32);
            clear_session();
            break;
        case SESSION:
            store_bytes(SESSION_KEY, action + 1, 32);
            store_bytes(SESSION_TARGET, action + 33, 20);
            store_bytes(SESSION_SELECTOR, action + 53, 4);
            sstore32(SESSION_EXPIRY, read_u32(action + 57), BUFFER);
            sstore32(SESSION_GAS, read_u32(action + 61), BUFFER);
            break;
        case REVOKE:
            clear_session();
            break;
        case GUARDIANS:
            for (uint32_t i = 0; i < action[2]; ++i)
                store_bytes(GUARDIAN_BASE + i, action + 3 + i * 32, 32);
            sstore32(COUNT, action[2], BUFFER);
            sstore32(THRESHOLD, action[1], BUFFER);
            break;
        default: revert();
    }
    return_(1);
}

int main(void) {
    uint32_t phase = aa_phase(), len = calldatalen();
    if (phase == 1) validate(len);
    if (phase == 2) execute(len);
    if (phase != 0 || len != 1) revert();
    uint8_t method;
    read_exact(&method, 0, 1);
    switch (method) {
        case VERSION: return_(1);
        case GUARDIAN_COUNT: return_(sload32(COUNT, BUFFER));
        case GUARDIAN_THRESHOLD: return_(sload32(THRESHOLD, BUFFER));
        case SESSION_ACTIVE: return_(session_active());
        default: revert();
    }
}
