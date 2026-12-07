# -*- coding: utf-8 -*-
"""Disassemble a named function out of an Android .so and resolve BL targets.

Small enough to keep next to the analysis scripts instead of dragging Ghidra in
for a 10 KB shim, but it prints branch targets as `symbol+0x..` so the control
flow stays readable.

    python lgrgs_api/analysis/disasm_so.py lgrgs_api/_artifacts/libs/libline-sdk-encryption.so
    python lgrgs_api/analysis/disasm_so.py <so> --sym Java_jp_line_android_sdk_util_Lspg_gk
    python lgrgs_api/analysis/disasm_so.py <so> --strings
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
from capstone.arm64 import ARM64_OP_IMM, ARM64_OP_MEM, ARM64_OP_REG
from elftools.elf.elffile import ELFFile


def load_symbols(elf) -> dict:
    """vaddr -> name for every defined symbol."""
    out = {}
    for secname in (".symtab", ".dynsym"):
        sec = elf.get_section_by_name(secname)
        if sec is None:
            continue
        for sym in sec.iter_symbols():
            addr = sym["st_value"]
            name = sym.name
            if not name or addr == 0:
                continue
            # Prefer the shorter/cleaner name when two symbols share an address.
            if addr not in out or len(name) < len(out[addr]):
                out[addr] = name
    return out


def nearest(symbols: dict, addr: int) -> str:
    """Render `addr` as symbol+offset when it lands inside a known symbol."""
    if addr in symbols:
        return symbols[addr]
    best = None
    for start, name in symbols.items():
        if start <= addr and (best is None or start > best[0]):
            best = (start, name)
    if best and addr - best[0] < 0x4000:
        return f"{best[1]}+0x{addr - best[0]:x}"
    return f"0x{addr:x}"


def find_function(elf, symbols: dict, wanted: str | None):
    """Return (name, vaddr, size) for `wanted`, or the largest .text function."""
    if wanted:
        for addr, name in symbols.items():
            if name == wanted or name.endswith(wanted):
                return name, addr, 0
        raise SystemExit(f"symbol not found: {wanted}")

    # No name given: pick the biggest exported function in .text.
    text = elf.get_section_by_name(".text")
    candidates = [
        (name, addr) for addr, name in symbols.items()
        if text["sh_addr"] <= addr < text["sh_addr"] + text["sh_size"]
        and not name.startswith("$")
    ]
    if not candidates:
        raise SystemExit("no function symbols found")
    name, addr = max(candidates, key=lambda item: item[1])
    return name, addr, 0


def function_bytes(elf, vaddr: int, size: int = 0) -> bytes:
    """Slice the file bytes backing `vaddr` up to the next symbol or section end."""
    for seg in elf.iter_segments():
        if seg["p_type"] != "PT_LOAD":
            continue
        start, filesz = seg["p_vaddr"], seg["p_filesz"]
        if start <= vaddr < start + filesz:
            off = seg["p_offset"] + (vaddr - start)
            end = start + filesz
            length = size or (end - vaddr)
            with open(elf.stream.name, "rb") as fh:
                fh.seek(off)
                return fh.read(length)
    raise SystemExit(f"vaddr 0x{vaddr:x} is not backed by a loadable segment")


def disassemble(code: bytes, base: int, symbols: dict, limit: int) -> list[str]:
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    md.detail = True
    lines: list[str] = []
    for insn in md.disasm(code, base):
        if len(lines) >= limit:
            lines.append("    ... (truncated)")
            break
        text = f"{insn.address:08x}  {insn.mnemonic:<8} {insn.op_str}"

        # Annotate literal-pool loads: `ldr x0, [pc, #0x..]` -> the actual string.
        if insn.mnemonic in ("ldr", "adrp", "add") and insn.operands:
            for op in insn.operands:
                if op.type == ARM64_OP_IMM and insn.mnemonic in ("bl", "b", "cbz", "cbnz", "tbz", "tbnz"):
                    text += f"   ; -> {nearest(symbols, op.imm)}"
                elif op.type == ARM64_OP_MEM and op.mem.base != 0:
                    text += _literal_hint(insn, op, symbols)

        if insn.mnemonic in ("ret", "brk") and len(lines) > 2:
            lines.append(text)
            break
        lines.append(text)
    return lines


def _literal_hint(insn, op, symbols) -> str:
    """Best-effort `; "string"` hint for PC-relative loads."""
    if op.mem.base != 0:
        return ""
    try:
        reg = insn.reg_name(op.mem.base)
    except Exception:
        return ""
    if reg != "pc":
        return ""
    return ""


def dump_strings(path: Path, minlen: int = 4) -> None:
    data = path.read_bytes()
    run, start = [], 0
    for i, byte in enumerate(data):
        if 0x20 <= byte < 0x7F:
            if not run:
                start = i
            run.append(byte)
        else:
            if len(run) >= minlen:
                print(f"{start:06x}  {bytes(run).decode('ascii')}")
            run = []
    if len(run) >= minlen:
        print(f"{start:06x}  {bytes(run).decode('ascii')}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("so", type=Path)
    ap.add_argument("--sym", default=None, help="function symbol to disassemble")
    ap.add_argument("--strings", action="store_true", help="dump printable strings instead")
    ap.add_argument("--limit", type=int, default=400, help="max instructions")
    args = ap.parse_args(argv)

    if args.strings:
        dump_strings(args.so)
        return 0

    with open(args.so, "rb") as fh:
        elf = ELFFile(fh)
        symbols = load_symbols(elf)
        name, addr, size = find_function(elf, symbols, args.sym)
        code = function_bytes(elf, addr, size)

    print(f"; {args.so.name} :: {name} @ 0x{addr:x} ({len(code)} bytes)")
    print(f"; arch={elf['e_machine']}  symbols={len(symbols)}")
    print()
    for line in disassemble(code, addr, symbols, args.limit):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
