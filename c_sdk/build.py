# SPDX-License-Identifier: GPL-3.0-or-later
"""Build C contract to RV32I binary."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# nosemgrep: subprocess calls are build tools using controlled inputs
# ruff: noqa: S603

SDK_ROOT = Path(__file__).parent
INCLUDE = SDK_ROOT / "include"
LINKER = SDK_ROOT / "linker" / "rv32i.ld"
CRT0 = SDK_ROOT / "lib" / "crt0.S"
MEM_C = SDK_ROOT / "lib" / "mem.c"

TOOLCHAIN_PREFIX = os.environ.get("RISCV_PREFIX", "riscv-none-elf-")


def _find_tool(name: str) -> str:
    executable = TOOLCHAIN_PREFIX + name
    local = SDK_ROOT.parent / "tools" / "bin"
    return shutil.which(executable) or shutil.which(executable, path=str(local)) or executable


GCC = _find_tool("gcc")
OBJCOPY = _find_tool("objcopy")
CFLAGS = [
    "-march=rv32i", "-mno-relax", "-mabi=ilp32",
    "-nostdlib", "-nostartfiles",
    "-ffreestanding", "-fno-builtin",
    "-O2", "-g",
    "-Wall", "-Wextra",
    f"-I{INCLUDE}",
    f"-T{LINKER}",
]


def _initializer(data: bytes) -> str:
    """DVM has separate instruction and zero-filled data memory."""
    lines = [".section .dvm_init,\"ax\"", ".global dvm_init", "dvm_init:", "la t0, __data_start"]
    for offset in range(0, len(data), 4):
        word = int.from_bytes(data[offset:offset + 4], "little")
        if offset and offset % 2048 == 0:
            lines.extend(["addi t0, t0, 1024"] * 2)
        if word:
            lines.extend([f"li t1, {word:#x}", f"sw t1, {offset % 2048}(t0)"])
    return "\n".join([*lines, "ret", ""])


def compile_contract(src_path: Path, out_path: Path) -> bool:
    """Link twice to embed initialized RAM as RV32I stores."""
    project_temp = SDK_ROOT.parent / "tmp_build"
    project_temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=project_temp) as folder:
        temp = Path(folder)
        env = dict(os.environ, TMP=folder, TEMP=folder, TMPDIR=folder)
        elf = temp / "contract.elf"
        init = temp / "init.S"
        data = temp / "data.bin"
        compile_cmd: list[str | Path] = [GCC, *CFLAGS, CRT0, MEM_C, src_path, init, "-o", elf]
        try:
            for section, output in ((".data", data), (".text", out_path)):
                image = data.read_bytes() if data.exists() else b""
                init.write_text(_initializer(image), encoding="ascii")
                subprocess.run(compile_cmd, env=env, check=True)
                subprocess.run([OBJCOPY, "-O", "binary", "-j", section, elf, output],
                               env=env, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"Build failed: {exc}", file=sys.stderr)
            return False
        return True


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <source.c> <output.bin>")
        sys.exit(1)
    ok = compile_contract(Path(sys.argv[1]), Path(sys.argv[2]))
    sys.exit(0 if ok else 1)
