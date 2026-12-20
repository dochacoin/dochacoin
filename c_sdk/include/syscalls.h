/* SPDX-License-Identifier: GPL-3.0-or-later */

#ifndef SYSCALLS_H
#define SYSCALLS_H

#include "dochacoin.h"
#include "string.h"

// DVM reads 64 bytes at a6 on every ECALL, even without a response.
static inline uint32_t dvm_ecall(uint32_t number, uint32_t x1, uint32_t x2,
                                 uint32_t x3, uint32_t x4, vaddr_t buffer) {
    register uint32_t a0 __asm__("a0") = number;
    register uint32_t a1 __asm__("a1") = x1;
    register uint32_t a2 __asm__("a2") = x2;
    register uint32_t a3 __asm__("a3") = x3;
    register uint32_t a4 __asm__("a4") = x4;
    register uint32_t a6 __asm__("a6") = buffer;
    __asm__ volatile ("ecall" : "+r"(a0)
                      : "r"(a1), "r"(a2), "r"(a3), "r"(a4), "r"(a6) : "memory");
    return a0;
}

// RV32I u256 is little-endian (w[0] least significant), host slots are big-endian.
static inline u256 dvm_reverse_word(const u256 *input) {
    u256 result;
    for (unsigned i = 0; i < 32; ++i)
        ((uint8_t *)&result)[i] = ((const uint8_t *)input)[31 - i];
    return result;
}

static inline uint32_t sload256(const u256 *key, vaddr_t out_buffer) {
    u256 encoded = dvm_reverse_word(key);
    uint32_t low = dvm_ecall(SYS_SLOAD, (vaddr_t)&encoded, 0, 0, 0, out_buffer);
    u256 raw;
    memcpy(&raw, (void *)out_buffer, sizeof(raw));
    u256 value = dvm_reverse_word(&raw);
    memcpy((void *)out_buffer, &value, sizeof(value));
    return low;
}

static inline uint32_t sstore256(const u256 *key, const u256 *value, vaddr_t buffer) {
    u256 k = dvm_reverse_word(key);
    u256 v = dvm_reverse_word(value);
    return dvm_ecall(SYS_SSTORE, (vaddr_t)&k, (vaddr_t)&v, 0, 0, buffer);
}

static inline uint32_t sload32(uint32_t key, vaddr_t out_buffer) {
    u256 k = {{key}};
    return sload256(&k, out_buffer);
}

static inline uint32_t sstore32(uint32_t key, uint32_t value, vaddr_t buffer) {
    u256 k = {{key}}, v = {{value}};
    return sstore256(&k, &v, buffer);
}

/// @name Deprecated API (use sload256/sstore256 or sload32/sstore32)
/// @{

// DEPRECATED: Use sload256() instead
// This alias will be removed in a future version
#define sload(key, out_buffer) sload256(key, out_buffer)

// DEPRECATED: Use sstore256() instead
// This alias will be removed in a future version
#define sstore(key, value, buffer) sstore256(key, value, buffer)

/// @}

// Host addresses are right-aligned in a 32-byte response.
static inline void dvm_address(uint32_t number, vaddr_t out) {
    uint8_t response[64] __attribute__((aligned(64)));
    dvm_ecall(number, 0, 0, 0, 0, (vaddr_t)response);
    memcpy((void *)out, response + 12, sizeof(address_t));
}

static inline void caller(vaddr_t out) { dvm_address(SYS_CALLER, out); }
static inline void address(vaddr_t out) { dvm_address(SYS_ADDRESS, out); }

// Native balances use little-endian u256 values directly in VM memory.
static inline uint32_t balance(const address_t *target, u256 *out) {
    return dvm_ecall(SYS_BALANCE, (vaddr_t)target, (vaddr_t)out, 0, 0, 0);
}

static inline uint32_t chain_id(void) {
    return dvm_ecall(SYS_CHAINID, 0, 0, 0, 0, 0);
}

// Zero indicates that the AA v0.2 block-height syscall is inactive.
static inline uint32_t block_height(void) {
    return dvm_ecall(SYS_BLOCKHEIGHT, 0, 0, 0, 0, 0);
}

// 0: ordinary call, 1: native validation, 2: native execution.
static inline uint32_t aa_phase(void) {
    return dvm_ecall(SYS_AA_PHASE, 0, 0, 0, 0, 0);
}

// Only the executing contract's own balance can fund this transfer.
static inline uint32_t transfer(const address_t *target, const u256 *amount) {
    return dvm_ecall(SYS_TRANSFER, (vaddr_t)target, (vaddr_t)amount, 0, 0, 0);
}

// Returns 1 on success. Optional result receives zero on failure.
static inline uint32_t call(const address_t *target, const void *data, uint32_t len,
                            uint32_t gas, uint32_t *result) {
    uint32_t response[16] __attribute__((aligned(64)));
    uint32_t ok = dvm_ecall(SYS_CALL, (vaddr_t)target, (vaddr_t)data, len, gas,
                            (vaddr_t)response);
    if (result) *result = response[0];
    return ok;
}

static inline uint32_t calldatalen(void) {
    return dvm_ecall(SYS_CALLDATALENGTH, 0, 0, 0, 0, 0);
}

static inline uint32_t calldatacopy(vaddr_t dst, uint32_t offset, uint32_t len) {
    return dvm_ecall(SYS_CALLDATAREAD, dst, offset, len, 0, 0);
}

static inline void blake3(vaddr_t data, uint32_t len, vaddr_t out) {
    uint8_t response[64] __attribute__((aligned(64)));
    dvm_ecall(SYS_BLAKE3, data, len, 0, 0, (vaddr_t)response);
    memcpy((void *)out, response, 32);
}

static inline int sigverify(vaddr_t pubkey_sig, vaddr_t msg, uint32_t msg_len) {
    return dvm_ecall(SYS_SIGVERIFY, pubkey_sig, msg, msg_len, 0, 0);
}

static inline __attribute__((noreturn)) void return_(uint32_t value) {
    dvm_ecall(SYS_RETURN, value, 0, 0, 0, 0);
    __builtin_unreachable();
}

static inline __attribute__((noreturn)) void revert(void) {
    dvm_ecall(SYS_REVERT, 0, 0, 0, 0, 0);
    __builtin_unreachable();
}

// Topics are contiguous raw digests, with no integer byte-order conversion.
typedef struct { uint8_t bytes[32]; } topic_t;

static inline void log(const topic_t *topics, uint32_t count, vaddr_t data, uint32_t len) {
    dvm_ecall(SYS_LOG, (vaddr_t)topics, count, data, len, 0);
}

#endif
