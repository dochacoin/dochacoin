# SPDX-License-Identifier: GPL-3.0-or-later

# C SDK for Dochacoin Smart Contracts

This SDK allows writing smart contracts for the Dochacoin blockchain in C, compiled to RV32I bytecode.

## Prerequisites

- **RISC-V GCC toolchain** (`riscv-none-elf-gcc`) - available from [xPack](https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack/releases)
- **Python 3.11+** - for build scripts and testing
- **Dochacoin node** - for deploying contracts

## Quick Start

```bash
# 1. Install RISC-V GCC (xPack recommended)
# Download from: https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack/releases
# Extract to ./tools/ directory

# 2. Generate syscall numbers from the node's smartcontract.py
cd c_sdk
python generate_syscalls.py

# 3. Compile a contract
python build.py examples/counter/main.c counter.bin

# 4. Deploy via node (using RPC or CLI)
# The .bin file contains raw RV32I bytecode ready for deployment
```

## SDK Structure

```
c_sdk/
├── include/
│   ├── dochacoin.h          # Main types and constants
│   ├── syscalls.h           # Syscall wrappers (sload, sstore, etc.)
│   ├── string.h             # Basic string/memory functions
│   ├── stdint.h             # Freestanding stdint types
│   └── syscall_numbers.h    # Auto-generated from smartcontract.py
├── linker/
│   └── rv32i.ld             # Linker script for 4 MiB VM memory
├── lib/
│   └── crt0.S               # Startup code (_start → main())
├── examples/
│   ├── counter/             # Simple counter contract
│   ├── token/               # ERC20-like token
│   └── multisig/            # Threshold multisig
├── build.py                 # Compilation helper
├── generate_syscalls.py     # Auto-generate syscall_numbers.h
└── README.md                # This file
```

## API Reference

### Types (`dochacoin.h`)

```c
// 20-byte address (wallet or contract)
typedef struct { uint8_t bytes[20]; } address_t;

// 256-bit word (8 x 32-bit words = 32 bytes)
typedef struct { uint32_t w[8]; } u256;

// VM memory pointer (32-bit address in 4 MiB space)
typedef uint32_t vaddr_t;
```

### Syscall Wrappers (`syscalls.h`)

```c
// Storage
uint32_t sload32(uint32_t key, vaddr_t out_buffer);
uint32_t sload256(const u256 *key, vaddr_t out_buffer);
uint32_t sstore32(uint32_t key, uint32_t value, vaddr_t buffer);
uint32_t sstore256(const u256 *key, const u256 *value, vaddr_t buffer);

// Context
void caller(vaddr_t out);      // Write 20-byte caller address to out
void address(vaddr_t out);     // Write 20-byte contract address to out

// Calldata
uint32_t calldatalen(void);
uint32_t calldatacopy(vaddr_t dst, uint32_t offset, uint32_t len);

// Crypto
void blake3(vaddr_t data, uint32_t len, vaddr_t out);
int sigverify(vaddr_t pubkey_sig, vaddr_t msg, uint32_t msg_len);

// Control flow
void return_(uint32_t value);  // Success with 32-bit return value
void revert(void);             // Abort, discard storage changes

// Events
void log(const topic_t *topics, uint32_t topics_count, vaddr_t data, uint32_t data_len);
```

### Calling another contract

See [forward](examples/forward/main.c) for a complete example.

```c
uint32_t call(const address_t *target, const void *data, uint32_t len,
              uint32_t gas, uint32_t *result);
```

Returns 1 for success and 0 for failure. The optional result pointer
receives the 32-bit return value or zero on failure. The callee sees the
calling contract as its caller and uses its own storage. No coins move.
Reentrant calls can see pending writes. Only successful calls merge writes
and events. Reverting the outer call discards all nested changes.

Each call costs 5,000 gas plus 1 per accepted input byte and the gas used
by the callee. The child budget is capped at the remaining gas. An explicit
revert consumes the child's full budget. Missing code, zero gas limit, input
over 64 KiB or depth beyond 8 frames (including the entry contract) return
failure. Invalid input pointers or insufficient gas for overhead abort the caller.

### Memory Layout

- **VM Memory**: 4 MiB at `0x00000000`–`0x003FFFFF`
- **Stack**: Grows down from `0x00400000` (top of memory)
- **No heap**: Contracts use static allocation only

### Example: Counter Contract

```c
#include "dochacoin.h"
#include "syscalls.h"

#define COUNTER_KEY 0

int main(void) {
    static uint8_t buf[64] __attribute__((aligned(64)));
    uint32_t value = sload32(COUNTER_KEY, (vaddr_t)buf);
    value += 1;
    sstore32(COUNTER_KEY, value, (vaddr_t)buf);
    return_(value);
    return 0;
}
```

## Building Contracts

```bash
# Using the build helper
python build.py examples/counter/main.c counter.bin

```

Set RISCV_PREFIX to select a different toolchain prefix, e.g. riscv64-unknown-elf-.
Use build.py for both link passes. DVM starts with zeroed RAM separate from
instruction bytes. The first link collects constants and initialized data at
0x100000. The second embeds startup instructions to populate RAM on every call.
Large initializers increase bytecode size and gas consumption.

Storage uses little-endian u256 words in C (w[0] is least significant).
Wrappers convert keys and values to big-endian host slots. Rebuilding changes
contract addresses and the storage encoding compared with the original SDK.
Event topics are contiguous 32-byte raw digests.

## Example protocols

These examples are for local testing. Deployment stores code only. The first
call selects the initial token holder or multisig configuration. Do not use
these examples for funds on a public network.

- Token accepts empty calldata once to initialize the caller's balance.
  Amounts are unsigned little-endian 32-bit integers.
- Multisig records approvals only. Empty initialization selects the caller
  as sole owner. Alternatively send 0, threshold, count (one byte each)
  followed by up to ten distinct 20-byte owner addresses. Membership is fixed.
  Methods 5, 6 and 7 return count, threshold and nonce. Method 8 accepts
  a 32-byte digest followed by exactly threshold pairs of public key (32 bytes)
  and signature (64 bytes). Sign the contract address, current nonce (4 bytes
  little-endian) and digest concatenated in that order. Slot 4 holds the latest
  approved digest as a little-endian integer. Methods 1�4 revert because
  execution and configuration changes are unsupported.

## Testing

```bash
# From the repository root
python -m unittest c_sdk.test_c_sdk -v
```

## Deployment

Contracts are deployed via kind=1 transaction (contract deploy):

1. Compile contract to `.bin` (raw RV32I bytecode)
2. Submit deploy transaction with `data = bytecode`
3. Contract address = `BLAKE3("dochacoin:contract:" + bytecode)[:20]`
4. Call via kind=2 transaction with calldata

## Limits

| Limit | Value |
|-------|-------|
| Max calldata | 1 MiB |
| Max log topics | 4 |
| Max topic size | 32 bytes |
| Max log data | 64 KiB |
| Return data | 8 bytes |
| VM memory | 4 MiB |

## Notes

- **No malloc/heap**: Use static memory allocation
- **No stdlib**: Only functions in `string.h` and syscall wrappers
- **Register ABI**: Syscalls use `a0`=num, `a1`–`a4`=args, `a6`=64-byte buffer
- **Gas**: Each instruction = 2 gas; host syscalls charge additional gas
- **Storage**: 256-bit keys/values; keys are namespaced per contract