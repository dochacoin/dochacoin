# SPDX-License-Identifier: GPL-3.0-or-later
"""CI tests for C SDK: compile examples and run via DVM."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from unittest.mock import patch

import db
import identity
import smartcontract as sc
from c_sdk import build
from c_sdk.build import compile_contract

SDK_ROOT = Path(__file__).parent
EXAMPLES_DIR = SDK_ROOT / "examples"


class TestCContract(unittest.TestCase):
    def test_headers_exist_and_have_content(self):
        """All SDK headers should exist and have expected content."""
        sdk_root = SDK_ROOT

        # Check all required headers exist
        required_headers = [
            "dochacoin.h", "syscalls.h", "string.h",
            "stdint.h", "syscall_numbers.h",
        ]
        for header in required_headers:
            header_path = sdk_root / "include" / header
            assert header_path.exists(), f"Missing header: {header}"
            content = header_path.read_text()
            assert len(content) > 0, f"Empty header: {header}"

        # Check dochacoin.h has key definitions
        dochacoin = (sdk_root / "include" / "dochacoin.h").read_text()
        assert "address_t" in dochacoin
        assert "u256" in dochacoin
        assert "vaddr_t" in dochacoin
        assert "SYS_SLOAD" in dochacoin or "syscall_numbers.h" in dochacoin

        # Check syscalls.h has all syscall wrappers
        syscalls = (sdk_root / "include" / "syscalls.h").read_text()
        for func in ["sload", "sstore", "caller", "address", "calldatalen", "calldatacopy",
                      "blake3", "sigverify", "return_", "revert", "log", "balance", "transfer"]:
            assert func in syscalls, f"Missing syscall wrapper: {func}"

        # Check string.h has string functions
        string_h = (sdk_root / "include" / "string.h").read_text()
        for func in ["memcpy", "memset", "memcmp", "strlen", "strcmp"]:
            assert func in string_h, f"Missing string function: {func}"

        # Check linker script
        linker = (sdk_root / "linker" / "rv32i.ld").read_text()
        assert "MEMORY" in linker
        assert "4M" in linker
        assert "_start" in linker

        # Check crt0.S
        crt0 = (sdk_root / "lib" / "crt0.S").read_text()
        assert "_start" in crt0
        assert "0x00400000" in crt0
        assert "ecall" in crt0

    def test_syscall_numbers_generated(self):
        """generate_syscalls.py produces correct syscall_numbers.h"""
        import subprocess
        import sys

        sdk_root = SDK_ROOT
        result = subprocess.run([
            sys.executable, "generate_syscalls.py"
        ], capture_output=True, text=True, cwd=sdk_root)

        assert result.returncode == 0, f"Generation failed: {result.stderr}"

        header = (sdk_root / "include" / "syscall_numbers.h").read_text()

        # Check all syscalls present
        expected = {
            "SYS_SLOAD": 1,
            "SYS_SSTORE": 2,
            "SYS_CALLER": 3,
            "SYS_ADDRESS": 4,
            "SYS_CALL": 5,
            "SYS_REVERT": 6,
            "SYS_CALLDATALENGTH": 7,
            "SYS_CALLDATAREAD": 8,
            "SYS_BLAKE3": 9,
            "SYS_SIGVERIFY": 10,
            "SYS_RETURN": 11,
            "SYS_LOG": 12,
            "SYS_BALANCE": 13,
            "SYS_TRANSFER": 14,
            "SYS_CHAINID": 15,
            "SYS_BLOCKHEIGHT": 16,
            "SYS_AA_PHASE": 17,
        }

        for name, value in expected.items():
            assert f"#define {name} {value}" in header, f"Missing {name}={value}"

        # Check AUTO-GENERATED comment
        assert "AUTO-GENERATED" in header
        assert "DO NOT EDIT" in header

    def test_build_helper_exists(self):
        """build.py exists and has compile_contract function."""
        import inspect
        sig = inspect.signature(compile_contract)
        assert list(sig.parameters.keys()) == ["src_path", "out_path"]
        assert sig.return_annotation is bool

    def compile(self, source):
        with tempfile.TemporaryDirectory(dir=SDK_ROOT.parent) as folder:
            binary = Path(folder) / "contract.bin"
            self.assertTrue(compile_contract(source, binary))
            self.code = binary.read_bytes()
        self.address = sc.contract_address(self.code)
        self.state = {}

    def call(self, data=b"", caller=bytes(range(20)), *, success=True):
        result = sc.execute_contract(self.code, self.address, caller, data, 500_000,
                                     reader=lambda key: self.state.get(key, 0))
        self.assertEqual(result.success, success, result)
        if not success:
            self.assertEqual(result.writes, {})
            return None
        self.state.update(result.writes)
        self.assertEqual(len(result.return_data), 8)
        self.events = result.events
        return int.from_bytes(result.return_data, "big")

    def test_forward(self):
        self.compile(EXAMPLES_DIR / "forward/main.c")
        target = bytes(range(20))
        child = sc.assemble(
            sc.addi(10, 0, sc.SYS_CALLER), sc.ecall(),
            sc.addi(11, 10, 0), sc.addi(10, 0, sc.SYS_RETURN), sc.ecall(),
        )
        with patch.object(db, "read_code", return_value=child) as lookup:
            self.assertEqual(self.call(target), int.from_bytes(self.address[-4:], "big"))
            lookup.assert_called_once_with(target)
            lookup.return_value = sc.assemble(sc.addi(10, 0, sc.SYS_CALLDATALENGTH), sc.ecall())
            self.assertEqual(self.call(target + b"abc"), 3)
            lookup.return_value = None
            self.call(target, success=False)

    def test_counter_contract(self):
        self.compile(EXAMPLES_DIR / "counter/main.c")
        self.assertEqual([self.call() for _ in range(3)], [1, 2, 3])
        slot = sc.storage_key(self.address, 0)
        self.state[slot] = (1 << 224) - 1
        self.assertEqual(self.call(), 0)
        self.assertEqual(self.state[slot], 1 << 224)

    def test_counter_persistence(self):
        self.compile(EXAMPLES_DIR / "counter/main.c")
        with tempfile.TemporaryDirectory() as folder, patch.object(db, "DB_PATH", folder), \
                patch.object(db, "_db", None):
            try:
                sc.deploy_contract(self.code, bytes(20))
                for expected in (1, 2):
                    result = sc.call_contract(self.address, bytes(20), gas=200_000)
                    self.assertTrue(result.success)
                    db.close()
                    self.assertEqual(db.read_storage(self.address, 0), expected)
            finally:
                db.close()

    def test_token_contract(self):
        self.compile(EXAMPLES_DIR / "token/main.c")
        owner, other = bytes(range(20)), bytes(range(20, 40))
        self.assertEqual(self.call(), 1)
        self.call(caller=other, success=False)
        self.assertEqual(self.call(b"\x00"), 1_000_000)
        amount = (20).to_bytes(4, "little")
        self.assertEqual(self.call(b"\x02" + owner + amount), 1)
        self.assertEqual(self.call(b"\x01" + owner), 1_000_000)
        self.assertEqual(self.call(b"\x03" + other + amount), 1)
        self.assertEqual(self.call(b"\x05" + owner + other + amount, other), 1)
        self.assertEqual(self.call(b"\x01" + other), 20)
        self.assertEqual(self.call(b"\x01" + owner), 999_980)
        self.assertEqual(self.call(b"\x04" + owner + other), 0)
        large = (21).to_bytes(4, "little")
        self.assertEqual(self.call(b"\x03" + owner + large, other), 1)
        self.assertEqual(self.call(b"\x05" + other + owner + large), 0)
        self.assertEqual(self.call(b"\x04" + other + owner), 21)
        self.call(b"\x02", success=False)

    def test_multisig_contract(self):
        self.compile(EXAMPLES_DIR / "multisig/main.c")
        a, b = identity.Wallet.generate(), identity.Wallet.generate()
        self.assertEqual(self.call(b"\x00\x02\x02" + a.address + b.address), 1)
        self.assertEqual(self.call(b"\x06"), 2)
        digest = bytes(range(32))
        message = self.address + bytes(4) + digest
        signatures = b"".join(w.public_key + w.sign(message) for w in (a, b))
        approval = b"\x08" + digest + signatures
        self.call(b"\x01" + digest + signatures, success=False)
        self.assertEqual(self.call(approval), 1)
        self.assertEqual(self.call(b"\x07"), 1)
        self.call(approval, success=False)

    def test_256bit_storage(self):
        for level in ("-O0", "-O2", "-Os"):
            with self.subTest(level=level), patch.object(
                build, "CFLAGS", [level if flag == "-O2" else flag for flag in build.CFLAGS]
            ):
                self.compile(SDK_ROOT / "test_abi.c")
                self.assertEqual(self.call(), 0xdeadbeef)
                self.assertEqual(self.events, [([bytes(range(32)), bytes(range(32, 64))], b"ok")])
                self.assertEqual(self.state[sc.storage_key(self.address, 42)], 0xdeadbeef)
                key = int.from_bytes(bytes(range(32)), "little")
                value = int.from_bytes(bytes(range(32, 64)), "little")
                self.assertEqual(self.state[sc.storage_key(self.address, key)], value)
                self.call(b"x", success=False)


if __name__ == "__main__":
    unittest.main()
