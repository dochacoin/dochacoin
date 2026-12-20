/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "syscalls.h"

#ifndef SPONSOR_KEY_BYTES
#error "Supply the sponsor's 32 public key bytes"
#endif
#ifndef SPONSOR_ADDRESS_BYTES
#error "Supply the sponsor's 20 address bytes"
#endif
#ifndef ACCOUNT_CHAIN_ID
#error "Supply the expected chain ID"
#endif

#define MAX_OPS 8
#define OP_HEADER_SIZE 60
#define MAX_PAYLOAD_SIZE 9390
#define SIG_SIZE 64
#define LOCK 0
#define MAX_CALL_GAS 10000000u

static const uint8_t sponsor_key[32] = { SPONSOR_KEY_BYTES };
static const address_t sponsor_address = {{ SPONSOR_ADDRESS_BYTES }};
static const uint8_t signing_prefix[] = "dochacoin:paymaster:v1";
static uint8_t scratch[64] __attribute__((aligned(64)));
#define BUFFER ((vaddr_t)scratch)
#define MESSAGE_HEADER_SIZE (sizeof(signing_prefix) - 1 + 4 + 20)
static uint8_t message[MESSAGE_HEADER_SIZE + OP_HEADER_SIZE + MAX_PAYLOAD_SIZE];
#define OP (message + MESSAGE_HEADER_SIZE)

static uint32_t read_u32(const uint8_t *value) {
    return (uint32_t)value[0] | ((uint32_t)value[1] << 8) |
           ((uint32_t)value[2] << 16) | ((uint32_t)value[3] << 24);
}

static void read_exact(void *dst, uint32_t offset, uint32_t size) {
    if (calldatacopy((vaddr_t)dst, offset, size) != size) revert();
}

static uint32_t execute_operation(uint32_t offset, uint32_t total,
                                  const address_t *sender, uint32_t height) {
    if (offset > total || total - offset < OP_HEADER_SIZE) revert();
    read_exact(OP, offset, OP_HEADER_SIZE);

    address_t account;
    memcpy(&account, OP, sizeof(account));
    if (memcmp(OP + 20, sender, sizeof(*sender))) revert();
    uint32_t valid_after = read_u32(OP + 40);
    uint32_t valid_until = read_u32(OP + 44);
    uint32_t gas = read_u32(OP + 48);
    uint32_t fee = read_u32(OP + 52);
    uint32_t len = read_u32(OP + 56);
    if (!valid_after || height < valid_after || height > valid_until ||
        !gas || gas >= fee || fee > MAX_CALL_GAS || len < 6 ||
        len > MAX_PAYLOAD_SIZE ||
        total - offset < OP_HEADER_SIZE + len + SIG_SIZE) revert();
    read_exact(OP + OP_HEADER_SIZE, offset + OP_HEADER_SIZE, len);

    uint8_t signature[32 + SIG_SIZE];
    memcpy(signature, sponsor_key, 32);
    read_exact(signature + 32, offset + OP_HEADER_SIZE + len, SIG_SIZE);
    topic_t digest;
    blake3((vaddr_t)message, MESSAGE_HEADER_SIZE + OP_HEADER_SIZE + len,
           (vaddr_t)&digest);
    if (!sigverify((vaddr_t)signature, (vaddr_t)&digest, sizeof(digest))) revert();

    // Reserve key zero for the reentrancy lock; all other keys are digest slots.
    u256 key, zero = {{0}}, spent = {{1}};
    memcpy(&key, &digest, sizeof(key));
    if (!memcmp(&key, &zero, sizeof(key)) || sload256(&key, BUFFER)) revert();
    sstore256(&key, &spent, BUFFER);

    uint32_t result = 0;
    if (!call(&account, OP + OP_HEADER_SIZE, len, gas, &result) || result != 1)
        revert();
    u256 payment = {{fee}};
    if (!transfer(sender, &payment)) revert();
    log(&digest, 1, 0, 0);
    return offset + OP_HEADER_SIZE + len + SIG_SIZE;
}

int main(void) {
    if (chain_id() != ACCOUNT_CHAIN_ID || sload32(LOCK, BUFFER)) revert();
    uint32_t height = block_height();
    if (!height) revert();
    uint32_t total = calldatalen();
    uint8_t method;
    read_exact(&method, 0, 1);
    address_t sender;
    caller((vaddr_t)&sender);
    if (method == 2) {
        u256 amount;
        if (total != 33 || memcmp(&sender, &sponsor_address, sizeof(sender))) revert();
        read_exact(&amount, 1, sizeof(amount));
        if (!transfer(&sponsor_address, &amount)) revert();
        return_(1);
    }
    if (method != 1) revert();
    uint8_t count;
    read_exact(&count, 1, 1);
    if (!count || count > MAX_OPS) revert();

    uint32_t network = ACCOUNT_CHAIN_ID;
    memcpy(message, signing_prefix, sizeof(signing_prefix) - 1);
    memcpy(message + sizeof(signing_prefix) - 1, &network, sizeof(network));
    address((vaddr_t)(message + sizeof(signing_prefix) - 1 + sizeof(network)));
    sstore32(LOCK, 1, BUFFER);
    uint32_t offset = 2;
    for (uint32_t i = 0; i < count; ++i) {
        offset = execute_operation(offset, total, &sender, height);
    }
    if (offset != total) revert();
    sstore32(LOCK, 0, BUFFER);
    return_(1);
}
