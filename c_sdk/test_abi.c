// SPDX-License-Identifier: GPL-3.0-or-later
#include "syscalls.h"

static volatile uint32_t initial = 0xdeadbeef;
static volatile uint32_t table[4] = {1, 2, 3, 4};
static uint8_t buffer[64] __attribute__((aligned(64)));

int main(void) {
    vaddr_t buf = (vaddr_t)buffer;
    topic_t topics[2];
    for (unsigned i = 0; i < sizeof(topics); ++i)
        ((uint8_t *)topics)[i] = i;
    u256 key, value;
    memcpy(&key, topics, 32);
    memcpy(&value, topics + 1, 32);
    if (table[3] != 4 || !sstore256(&key, &value, buf)) revert();
    if (sload256(&key, buf) != value.w[0] || memcmp(buffer, &value, 32)) revert();
    if (!sstore32(42, initial, buf)) revert();
    key = (u256){{42}};
    if (sload256(&key, buf) != initial) revert();
    if (calldatalen()) {
        sstore32(42, 0, buf);
        revert();
    }
    log(topics, 2, (vaddr_t)"ok", 2);
    return_(sload32(42, buf));
}
